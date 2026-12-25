# -*- coding: utf-8 -*-
"""Draw HarnessPRD V3 architecture PNG (no function/API names). Clean PPT version."""
from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch, Rectangle, ConnectionPatch
from matplotlib import font_manager

for name in ("Microsoft YaHei", "SimHei", "PingFang SC", "Noto Sans CJK SC"):
    try:
        path = font_manager.findfont(name, fallback_to_default=False)
        if path and "DejaVu" not in path:
            plt.rcParams["font.family"] = name
            break
    except Exception:
        continue
plt.rcParams["axes.unicode_minus"] = False

OUTS = [
    Path(r"C:\Users\33990\Desktop\学习\八股项目算法面经\项目\HarnessPRD_V3_系统架构图.png"),
    Path(__file__).resolve().parent / "docs" / "HarnessPRD_V3_系统架构图.png",
    Path(__file__).resolve().parent / "HarnessPRD_V3_系统架构图.png",
]

fig, ax = plt.subplots(figsize=(22, 15), dpi=200)
ax.set_xlim(0, 100)
ax.set_ylim(0, 100)
ax.axis("off")
fig.patch.set_facecolor("#F7F8FA")
ax.set_facecolor("#F7F8FA")


def rounded(x, y, w, h, fc, title, body, ts=9.2, bs=7.0, ec="#52606D"):
    ax.add_patch(
        FancyBboxPatch(
            (x, y), w, h,
            boxstyle="round,pad=0.2,rounding_size=0.55",
            linewidth=1.15, edgecolor=ec, facecolor=fc, zorder=2,
        )
    )
    ax.text(x + w / 2, y + h - 0.7, title, ha="center", va="top", fontsize=ts,
            fontweight="bold", color="#1F2933", zorder=3)
    ax.text(x + w / 2, y + h - 1.85, body, ha="center", va="top", fontsize=bs,
            color="#3E4C59", linespacing=1.32, zorder=3)


def band(y, h, color, label):
    ax.add_patch(Rectangle((1.0, y), 98.0, h, facecolor=color, edgecolor="#CBD2D9",
                            linewidth=0.9, zorder=0))
    ax.text(1.8, y + h - 0.55, label, ha="left", va="top", fontsize=10.5,
            fontweight="bold", color="#243B53", zorder=1)


def arr(x1, y1, x2, y2, label="", dashed=False, color="#334E68", lw=1.4, label_off=(0, 0.45)):
    ax.add_patch(
        FancyArrowPatch(
            (x1, y1), (x2, y2),
            arrowstyle="-|>", mutation_scale=11, linewidth=lw,
            linestyle="--" if dashed else "-", color=color,
            shrinkA=1.5, shrinkB=1.5, zorder=4,
        )
    )
    if label:
        ax.text(
            (x1 + x2) / 2 + label_off[0], (y1 + y2) / 2 + label_off[1], label,
            ha="center", va="bottom", fontsize=6.4, color=color, zorder=6,
            bbox=dict(boxstyle="round,pad=0.12", fc="#FFFFFF", ec="none", alpha=0.92),
        )


# Title
ax.text(50, 98.5, "HarnessPRD / Vibe Coding V3  系统架构图", ha="center", va="top",
        fontsize=17.5, fontweight="bold", color="#102A43")
ax.text(50, 96.3, "对话式需求工作台 · 分层架构与数据流（模块职责 / 同步·异步 / 权威存储·快照缓存）",
        ha="center", va="top", fontsize=9.5, color="#486581")

# ===== ① =====
band(85.2, 9.8, "#E6F2FF", "① 接入层 / 前端交互层　　对外能力 · 用户入口 · 实时推送")
rounded(3.0, 86.0, 29.0, 7.5, "#D6EAF8", "结构化工作台入口",
        "登录与角色隔离\n结构化表单 + 澄清对话\n阶段视图与交付操作台")
rounded(35.5, 86.0, 29.0, 7.5, "#AED6F1", "实时进度通道",
        "长连接订阅进度与阶段\n断线重连：先全量快照再增量\n取消指令 / 人工审核回传")
rounded(68.0, 86.0, 29.0, 7.5, "#D6EAF8", "交付与配置入口",
        "基线确认与下游派生\n知识上传 / 交付包导出\n运行能力与降级观察")

# ===== ② =====
band(70.5, 13.2, "#E7F6EE", "② 业务编排核心层　　谁调度 · 谁校验门禁 · 谁做权限隔离 · 会话投影")
rounded(3.0, 71.5, 22.5, 10.5, "#D5F5E3", "方案会话编排",
        "工作台状态聚合\n阶段推进与现场恢复\n摘要作为生成事实源")
rounded(27.5, 71.5, 22.5, 10.5, "#A9DFBF", "生成任务调度",
        "创建后台长任务并排队\n飞行中任务上限控制\n同文档槽位冲突互斥")
rounded(52.0, 71.5, 22.5, 10.5, "#D5F5E3", "交付门禁",
        "生成前就绪校验拦截\n产物有序依赖检查\n基线未确认禁止脏派生")
rounded(76.5, 71.5, 20.5, 10.5, "#A9DFBF", "权限与隔离",
        "身份鉴权与令牌校验\n用户数据强隔离\n无协作共编边界")

# ===== ③ =====
band(41.0, 28.0, "#FFF4E6", "③ 任务执行与能力扩展层　　异步执行 · 多角色分工 · HITL · 外部扩展 · 收尾断言")
rounded(3.0, 57.0, 17.5, 10.5, "#FDEBD0", "异步任务执行器",
        "后台跑昂贵生成\n草稿节流落盘\n终态收尾 / 失败保留")
rounded(22.0, 57.0, 24.0, 10.5, "#FCF3CF", "多角色协作工作单元",
        "监督者：只路由与下任务\n检索者 / 写作者 / 评审者\n轮次预算防互相踢皮球")
rounded(48.0, 57.0, 21.5, 10.5, "#FDEBD0", "工具最小权限",
        "按角色白名单放行\n写作者不可越权跑门禁\n越权记入降级清单")
rounded(71.5, 57.0, 25.5, 10.5, "#FCF3CF", "轻量智能体通信",
        "信封式协作消息可观测\n结构化思考过程展示\n图内通信，非独立总线")

rounded(3.0, 42.5, 22.0, 12.5, "#F5CBA7", "人工审核分支（HITL）",
        "关键节点中断等人审\n通过 / 打回 / 取消\n超时默认放行防堵死\n断言失败可强制再审")
rounded(27.5, 42.5, 22.0, 12.5, "#F0B27A", "外部能力适配",
        "双角色：对外暴露能力\n与主动调用外部工具\n协议接入，失败可降级")
rounded(52.0, 42.5, 21.5, 12.5, "#F5CBA7", "离线记忆巩固",
        "热路径写入协作记忆\n冷路径压缩为巩固洞察\n不拖慢主生成链路")
rounded(75.5, 42.5, 21.5, 12.5, "#F0B27A", "质量断言收尾",
        "结构完整性检查\n是否完成必要检索\n有无权限越权\n高严重度标记待审")

# ===== ④ =====
band(24.8, 14.7, "#F3E8FF", "④ 存储与缓存层　　权威事实源 vs 非可靠快照（定位必须区分）")
rounded(5.0, 26.0, 42.0, 11.5, "#E8DAEF", "权威持久化存储（事实源）",
        "会话镜像 · 任务记录 · 文档版本链 · 知识分块\n正文与终态以本层为准\n完成顺序：先版本落盘，再更新工作台投影")
rounded(53.0, 26.0, 42.0, 11.5, "#D2B4DE", "非可靠快照缓存",
        "任务 / 会话快照，加速断线重连\n可丢失、可过期，重建自权威库\n不做幂等与终态的唯一真相")

# ===== ⑤ =====
band(5.2, 18.0, "#ECEFF1", "⑤ 基础设施 / 外部依赖层　　通用中间件 · 检索 · 模型 · 规范知识 · 可降级")
rounded(3.0, 6.2, 17.5, 14.8, "#D5D8DC", "大模型服务",
        "多厂商统一接入\n温度与预算策略\n可切换演示模式")
rounded(22.0, 6.2, 17.5, 14.8, "#E5E8E8", "向量检索与记忆",
        "语义召回与长期记忆\n挂掉自动降级\n不挡主流程")
rounded(41.0, 6.2, 17.5, 14.8, "#D5D8DC", "混合检索能力",
        "关键词 + 语义双路\n结果融合排序\n引用证据回传")
rounded(60.0, 6.2, 17.5, 14.8, "#E5E8E8", "技能规范知识包",
        "写作规范与模板\n按产物类型注入\n组织知识边界")
rounded(79.0, 6.2, 18.0, 14.8, "#D5D8DC", "进程内事件总线",
        "异步状态变更广播\n进度 / 审核 / 完成通知\n单进程阶段假设")

# ----- Flows (kept short & non-crossing) -----
# L1 -> L2
arr(17.5, 86.0, 14.0, 82.2, "提交生成任务", False, "#1F6FEB", 1.5)
arr(50.0, 86.0, 39.0, 82.2, "订阅进度", False, "#1F6FEB", 1.5)
arr(82.5, 86.0, 86.0, 82.2, "确认基线/导出", False, "#1F6FEB", 1.5)

# L2 controls
arr(39.0, 71.5, 39.0, 67.7, "同槽位冲突管控", False, "#B45309", 1.45, (3.8, 0.15))
arr(63.0, 71.5, 63.0, 67.7, "执行校验拦截", False, "#B45309", 1.45, (3.2, 0.15))

# L2 -> L3 async
arr(39.0, 71.5, 12.0, 67.7, "调度执行（异步）", True, "#C05621", 1.55, (-1.5, 0.35))

# L3 horizontal
arr(20.5, 62.0, 22.0, 62.0, "协作编排", False, "#9A3412", 1.35, (0, 0.55))
arr(46.0, 62.0, 48.0, 62.0, "过滤工具", False, "#9A3412", 1.35, (0, 0.55))
arr(12.0, 57.0, 12.0, 55.2, "可进入人审", False, "#7C3AED", 1.35, (2.6, 0.1))
arr(86.0, 57.0, 86.0, 55.2, "收尾断言", False, "#7B341E", 1.35, (-2.4, 0.1))

# HITL feedback short path along left
arr(14.0, 55.0, 50.0, 86.0, "人工审核决策回传", False, "#7C3AED", 1.25, (-6.5, -1.0))

# Event push on right rail
arr(97.2, 49.0, 97.2, 90.0, "状态变更通知 / 进度增量推送", True, "#0E7490", 1.45, (-6.5, 0))
arr(64.5, 89.5, 97.0, 90.0, "断线重连对齐", True, "#0E7490", 1.25, (0, 0.55))

# Persist / cache
arr(14.0, 42.5, 26.0, 37.7, "写入权威数据 / 版本落盘", False, "#5B21B6", 1.45, (2.5, 0.4))
arr(20.0, 42.5, 74.0, 37.7, "刷新快照（非权威）", True, "#A21CAF", 1.35, (0, 0.45))
arr(47.0, 31.5, 53.0, 31.5, "未命中则回源权威库", False, "#6B21A8", 1.35, (0, 0.55))
arr(26.0, 26.0, 30.0, 21.0, "读取权威数据", False, "#334155", 1.3, (3.5, 0.15))
arr(74.0, 26.0, 70.0, 21.0, "读取缓存快照", True, "#64748B", 1.3, (-3.2, 0.15))
arr(63.0, 42.5, 50.0, 21.0, "检索 / 记忆读写", False, "#475569", 1.25, (4.5, 0.2))

# Legend
ax.add_patch(FancyBboxPatch((1.5, 0.35), 97.0, 4.3, boxstyle="round,pad=0.18,rounding_size=0.35",
                             facecolor="white", edgecolor="#94A3B8", linewidth=1.0, zorder=2))
ax.text(3.0, 3.9, "图例与主链路", fontsize=9, fontweight="bold", color="#0F172A", va="top")
ax.annotate("", xy=(14, 2.85), xytext=(8, 2.85),
            arrowprops=dict(arrowstyle="-|>", color="#1F6FEB", lw=1.7))
ax.text(14.5, 2.85, "同步调用 / 校验拦截", fontsize=7.3, va="center", color="#334155")
ax.annotate("", xy=(42, 2.85), xytext=(36, 2.85),
            arrowprops=dict(arrowstyle="-|>", color="#C05621", lw=1.7, linestyle="--"))
ax.text(42.5, 2.85, "异步事件推送 / 后台任务", fontsize=7.3, va="center", color="#334155")
ax.text(68, 2.85, "权威持久化（事实源）  |  非可靠快照缓存  |  可降级外部依赖", fontsize=7.3, va="center", color="#334155")
ax.text(3.0, 1.2,
        "主链路：提交任务 → 门禁与冲突管控 → 异步执行（多角色 + 白名单）→ 可选 HITL → 权威落盘 + 快照刷新 → 实时通道推送；"
        "断线重连靠快照对齐，终态与版本以权威库为准。",
        fontsize=7.1, va="center", color="#475569")

fig.tight_layout(pad=0.25)
for p in OUTS:
    p.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(p, dpi=200, bbox_inches="tight", facecolor=fig.get_facecolor())
    print("wrote", p)
plt.close(fig)
