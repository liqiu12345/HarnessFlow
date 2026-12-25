# -*- coding: utf-8 -*-
"""
HarnessPRD V3 rich multi-panel architecture diagrams (PPT/resume style).
No function/API names. Stitch into one zoomable PNG.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch, Circle, Arc, Ellipse, Rectangle, Polygon
from matplotlib import font_manager
from PIL import Image

for name in ("Microsoft YaHei", "SimHei", "PingFang SC"):
    try:
        path = font_manager.findfont(name, fallback_to_default=False)
        if path and "DejaVu" not in path:
            plt.rcParams["font.family"] = name
            break
    except Exception:
        pass
plt.rcParams["axes.unicode_minus"] = False

ROOT = Path(__file__).resolve().parent
DESK = Path(r"C:\Users\33990\Desktop\学习\八股项目算法面经\项目")
PANEL_DIR = ROOT / "docs" / "arch_panels"
PANEL_DIR.mkdir(parents=True, exist_ok=True)


def new_fig(w=24, h=14):
    fig, ax = plt.subplots(figsize=(w, h), dpi=220)
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis("off")
    fig.patch.set_facecolor("#FAFBFC")
    ax.set_facecolor("#FAFBFC")
    return fig, ax


def card(ax, x, y, w, h, header, body, header_color, icon="●", body_size=6.8):
    # shadow
    ax.add_patch(FancyBboxPatch((x + 0.25, y - 0.25), w, h,
                                boxstyle="round,pad=0.15,rounding_size=0.7",
                                fc="#E5E7EB", ec="none", zorder=1))
    ax.add_patch(FancyBboxPatch((x, y), w, h,
                                boxstyle="round,pad=0.15,rounding_size=0.7",
                                fc="white", ec="#D1D5DB", lw=1.1, zorder=2))
    # header pill
    ax.add_patch(FancyBboxPatch((x + 0.6, y + h - 2.1), w - 1.2, 1.55,
                                boxstyle="round,pad=0.12,rounding_size=0.5",
                                fc=header_color, ec="none", zorder=3))
    ax.text(x + w / 2, y + h - 1.3, f"{icon}  {header}", ha="center", va="center",
            fontsize=8.5, fontweight="bold", color="white", zorder=4)
    ax.text(x + w / 2, y + h - 3.0, body, ha="center", va="top",
            fontsize=body_size, color="#374151", linespacing=1.35, zorder=4)


def pill(ax, x, y, w, h, text, color):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.1,rounding_size=0.45",
                                fc=color, ec="none", zorder=3))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center",
            fontsize=9.5, fontweight="bold", color="white", zorder=4)


def container(ax, x, y, w, h, title, border, fill):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.2,rounding_size=0.8",
                                fc=fill, ec=border, lw=1.6, zorder=0))
    pill(ax, x + 1.2, y + h - 2.4, min(28, w - 2), 1.8, title, border)


def arr(ax, x1, y1, x2, y2, label="", dashed=False, color="#1D4ED8", off=(0, 0.5)):
    ax.add_patch(FancyArrowPatch(
        (x1, y1), (x2, y2), arrowstyle="-|>", mutation_scale=12,
        lw=1.55, linestyle="--" if dashed else "-", color=color,
        shrinkA=2, shrinkB=2, zorder=5))
    if label:
        ax.text((x1 + x2) / 2 + off[0], (y1 + y2) / 2 + off[1], label,
                ha="center", va="bottom", fontsize=6.6, color=color, zorder=6,
                bbox=dict(boxstyle="round,pad=0.12", fc="white", ec="none", alpha=0.95))


def pedestal_node(ax, cx, cy, title, sub, color, symbol="◆"):
    # glowing pedestal
    ax.add_patch(Ellipse((cx, cy - 2.2), 9.5, 2.0, fc=color, alpha=0.25, zorder=1))
    ax.add_patch(Ellipse((cx, cy - 2.0), 8.2, 1.5, fc=color, alpha=0.45, zorder=2))
    # dome
    ax.add_patch(Circle((cx, cy + 1.2), 3.3, fc="#FFFFFF", ec=color, lw=2.0, alpha=0.95, zorder=3))
    ax.add_patch(Arc((cx, cy + 1.2), 6.2, 6.2, theta1=10, theta2=170, ec=color, lw=1.2, alpha=0.35, zorder=4))
    ax.text(cx, cy + 1.35, symbol, ha="center", va="center", fontsize=16, color=color, zorder=5)
    ax.text(cx, cy - 3.6, title, ha="center", va="top", fontsize=8.2, fontweight="bold", color="#111827", zorder=5)
    ax.text(cx, cy - 5.0, sub, ha="center", va="top", fontsize=6.3, color="#4B5563", zorder=5, linespacing=1.25)


def save(fig, name):
    path = PANEL_DIR / name
    fig.savefig(path, dpi=220, bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)
    print("panel", path)
    return path


# ===================== PANEL 1: Access + Orchestration =====================
def panel1():
    fig, ax = new_fig(24, 15)
    ax.text(50, 97.5, "HarnessPRD / Vibe Coding V3 · ① 接入与业务编排全景", ha="center",
            fontsize=16, fontweight="bold", color="#0F172A")
    ax.text(50, 95.0, "用户怎么进来 · 任务怎么被接收 · 谁做调度 / 门禁 / 权限 · 同步提交 vs 异步开跑",
            ha="center", fontsize=9, color="#64748B")

    container(ax, 2, 68, 96, 24, "① 接入层 / 前端交互层", "#2563EB", "#EFF6FF")
    card(ax, 5, 70, 28, 17, "结构化工作台入口",
         "登录与角色隔离（管理员 / 成员）\n结构化表单收集边界与验收\n澄清对话回填「需求摘要」\n摘要是后续生成的事实源\n阶段视图：表单→澄清→生成→审核",
         "#2563EB", "▣")
    card(ax, 36, 70, 28, 17, "实时进度通道",
         "长连接订阅任务进度与阶段\n断线重连：先对齐全量快照\n再接收增量进度片段\n支持取消指令回传\n支持人工审核决策回传",
         "#0EA5E9", "◈")
    card(ax, 67, 70, 28, 17, "交付与配置入口",
         "确认需求基线后才派生下游\n知识库上传进入检索池\n导出交付包（文档+质量报告）\n观察运行能力与降级状态\n模型 / 缓存 / 检索可用性提示",
         "#1D4ED8", "▢")

    container(ax, 2, 28, 96, 36, "② 业务编排核心层（调度真相 + 校验保险丝）", "#059669", "#ECFDF5")
    card(ax, 5, 31, 21.5, 26, "方案会话编排",
         "聚合工作台现场\n消息、摘要、文档投影\n活跃任务标识\n视图阶段服务端同步\n刷新后回到正确阶段\n会话是投影，不是正文权威",
         "#059669", "▤")
    card(ax, 28.5, 31, 21.5, 26, "生成任务调度",
         "创建后台长任务并立即返回\n飞行中任务数量上限排队\n同文档槽位冲突互斥\n生成与优化不可并行覆盖\n冲突时拒绝并提示已有任务\n调度负责「能不能开跑」",
         "#10B981", "◎")
    card(ax, 52, 31, 21.5, 26, "交付门禁",
         "生成前就绪校验拦截\n缺关键字段直接挡住\n下游依赖已确认基线\n优化需求后清空基线\n防止基于过期事实派生\n门禁负责「该不该花钱跑」",
         "#047857", "❖")
    card(ax, 75.5, 31, 19.5, 26, "权限与隔离",
         "身份令牌校验\n用户数据强隔离\n不可查看他人方案\n无协作共编边界\n管理能力与数据权限分离\n权限负责「你是谁」",
         "#065F46", "▣")

    # equation style
    ax.text(50, 24.5, "可调度条件 ≈  身份合法  +  门禁通过  +  无槽位冲突  +  飞行名额未满",
            ha="center", fontsize=9.5, fontweight="bold", color="#065F46",
            bbox=dict(boxstyle="round,pad=0.4", fc="#D1FAE5", ec="#059669", lw=1.2))

    arr(ax, 19, 70, 16, 57.5, "提交生成任务", False, "#1D4ED8")
    arr(ax, 50, 70, 39, 57.5, "订阅进度 / 回传决策", False, "#0284C7")
    arr(ax, 81, 70, 85, 57.5, "确认基线 / 导出", False, "#1D4ED8")
    arr(ax, 39, 31, 39, 22.5, "同槽位冲突管控", False, "#B45309", (4.5, 0.2))
    arr(ax, 63, 31, 63, 22.5, "执行校验拦截", False, "#B45309", (4.0, 0.2))
    arr(ax, 39, 31, 20, 16, "调度执行（异步）↓ 见下一分图", True, "#C2410C", (2, -0.2))

    ax.add_patch(FancyBboxPatch((2, 2), 96, 10, boxstyle="round,pad=0.15,rounding_size=0.5",
                                fc="white", ec="#CBD5E1", lw=1))
    ax.text(4, 10.5, "本分图边界", fontsize=8.5, fontweight="bold", color="#0F172A", va="top")
    ax.text(4, 8.2, "接入层只做交互与观测通道；编排层决定「谁能开任务、何时开、开哪种产物」。真正昂贵的模型协作、检索、人工审核在执行层完成。\n"
            "断线不等于取消：任务活在服务端。实时通道只是观测与回传口，不是任务生命周期本体。",
            fontsize=7.5, color="#475569", va="top")
    return save(fig, "01_access_orchestrate.png")


# ===================== PANEL 2: Execution deep =====================
def panel2():
    fig, ax = new_fig(24, 16)
    ax.text(50, 97.8, "HarnessPRD / Vibe Coding V3 · ② 任务执行与能力扩展（深入）", ha="center",
            fontsize=15.5, fontweight="bold", color="#0F172A")
    ax.text(50, 95.3, "异步执行器 · 多角色分工 · 工具白名单 · 轻量协作信封 · HITL · 外部能力 · 收尾断言 · 记忆巩固",
            ha="center", fontsize=8.8, color="#64748B")

    container(ax, 2, 72, 96, 20, "③-A 异步执行主链", "#D97706", "#FFFBEB")
    card(ax, 4, 74, 22, 14.5, "异步任务执行器",
         "接收已放行任务\n后台跑昂贵生成\n草稿周期性落盘\n终态：完成/失败/取消\n失败尽量保留半成品",
         "#D97706", "⚙")
    card(ax, 28, 74, 22, 14.5, "多角色协作单元",
         "监督者：只路由与下任务\n检索者：取证与补证据\n写作者：起草正文\n评审者：挑风险与结构问题\n轮次预算防互相踢皮球",
         "#F59E0B", "◎")
    card(ax, 52, 74, 22, 14.5, "工具最小权限",
         "按角色白名单放行\n检索者可检索/记忆/外联\n写作者偏只读检索\n评审者可跑结构校验\n越权记入降级清单",
         "#EA580C", "◈")
    card(ax, 76, 74, 20, 14.5, "轻量协作通信",
         "信封：来源/去向/类型/载荷\n可观测协作过程\n结构化思考过程展示\n非独立消息中间件\n服务观测，不替代状态机",
         "#B45309", "✉")

    # role swim
    container(ax, 2, 46, 55, 23, "③-B 角色职责边界（谁调度 / 谁执行 / 谁校验）", "#CA8A04", "#FEF9C3")
    pedestal_node(ax, 10, 56, "监督者", "只输出下一步\n与任务说明", "#2563EB", "◎")
    pedestal_node(ax, 24, 56, "检索者", "知识与记忆取证\n可调外部工具", "#059669", "◈")
    pedestal_node(ax, 38, 56, "写作者", "起草交付正文\n不可越权门禁", "#D97706", "✎")
    pedestal_node(ax, 50, 56, "评审者", "语义风险评审\n结构校验视角", "#DC2626", "◉")
    arr(ax, 13.5, 56, 20.5, 56, "下发任务", False, "#1D4ED8", (0, 0.7))
    arr(ax, 27.5, 56, 34.5, 56, "证据回传", False, "#059669", (0, 0.7))
    arr(ax, 41.5, 56, 46.5, 56, "提交评审", False, "#D97706", (0, 0.7))

    container(ax, 59, 46, 39, 23, "③-C 人工审核分支 HITL", "#7C3AED", "#F5F3FF")
    card(ax, 61, 48, 35, 17, "人工审核闸口",
         "关键节点中断，等待人审决策\n通过 → 继续收尾落盘\n打回 → 有限次回写修订\n取消 → 任务终止并保留草稿\n超时默认放行，防止永久卡住\n收尾断言失败可强制再进人审",
         "#7C3AED", "◎")

    container(ax, 2, 16, 47, 27, "③-D 外部能力适配（双角色）", "#0F766E", "#CCFBF1")
    card(ax, 4, 18, 21, 20, "对外暴露能力",
         "把检索 / 记忆 / 门禁\n以标准协议对外提供\n供外部助手平台调用\n能力边界清晰可关闭",
         "#0D9488", "◈")
    card(ax, 27, 18, 20, 20, "主动调用外部工具",
         "本系统作为调用方\n连接外部工具服务\n先发现工具再调用\n失败降级，不挡主生成",
         "#14B8A6", "⚒")

    container(ax, 51, 16, 47, 27, "③-E 收尾断言 + 记忆巩固", "#BE123C", "#FFE4E6")
    card(ax, 53, 18, 21, 20, "质量断言收尾",
         "结构完整性是否达标\n是否完成必要检索\n是否出现权限越权\n草稿是否为空\n高严重度 → 待审 / 强制人审",
         "#E11D48", "✔")
    card(ax, 76, 18, 20, 20, "离线记忆巩固",
         "热路径：协作中写记忆\n冷路径：压缩成巩固洞察\n下次生成可优先检索\n不拖慢主链路时延",
         "#F43F5E", "☽")

    arr(ax, 15, 74, 15, 69.2, "进入协作", True, "#C2410C")
    arr(ax, 39, 74, 39, 69.2, "角色路由", True, "#C2410C")
    arr(ax, 78, 74, 78, 65, "可进入人审", False, "#7C3AED", (-3, 0))
    arr(ax, 78, 48, 63.5, 38.2, "决策回传执行器", False, "#7C3AED", (3, 0.2))
    arr(ax, 15, 46, 15, 43.2, "需要外联时", True, "#0F766E")
    arr(ax, 86, 46, 86, 43.2, "终态前断言", False, "#BE123C")

    ax.add_patch(FancyBboxPatch((2, 2), 96, 11.5, boxstyle="round,pad=0.15,rounding_size=0.5",
                                fc="white", ec="#CBD5E1"))
    ax.text(4, 12.2, "执行层分工一句话", fontsize=8.5, fontweight="bold", color="#0F172A", va="top")
    ax.text(4, 10.0,
            "调度层决定「开不开」；执行器负责「怎么跑完」；多角色只在受限工具集里协作；HITL 是可控中断而不是聊天闲聊；\n"
            "外部能力是可插拔扩展；断言是确定性保险丝；记忆巩固是冷路径资产沉淀。进度推送走事件通道，落盘走权威存储（见下一分图）。",
            fontsize=7.4, color="#475569", va="top")
    return save(fig, "02_execution_deep.png")


# ===================== PANEL 3: Storage + consistency =====================
def panel3():
    fig, ax = new_fig(24, 15)
    ax.text(50, 97.5, "HarnessPRD / Vibe Coding V3 · ③ 存储一致性与隔离（深入底层）", ha="center",
            fontsize=15.5, fontweight="bold", color="#0F172A")
    ax.text(50, 95.0, "权威事实源 vs 快照缓存 · 版本链 · 用户隔离根键 · 冲突互斥 · 读写回源",
            ha="center", fontsize=9, color="#64748B")

    # root key
    pill(ax, 28, 88.5, 44, 3.2, "隔离根键：用户身份（所有业务数据按此隔离）", "#1D4ED8")
    arr(ax, 35, 88.5, 18, 82.5, "数据归属", False, "#2563EB")
    arr(ax, 50, 88.5, 50, 82.5, "", False, "#2563EB")
    arr(ax, 65, 88.5, 82, 82.5, "数据归属", False, "#2563EB")

    container(ax, 2, 58, 96, 24, "逻辑数据面（按用户隔离）", "#0F766E", "#F0FDFA")
    card(ax, 4, 60, 22, 18, "会话状态投影",
         "工作台现场镜像\n阶段 / 摘要 / 活跃任务\n方便一次拉齐前端\n不是正文长期权威",
         "#0D9488", "▤")
    card(ax, 28, 60, 22, 18, "任务执行记录",
         "任务状态机轨迹\n阶段、草稿、评审结果\n取消标记与错误原因\n异步真相源（执行中）",
         "#14B8A6", "▦")
    card(ax, 52, 60, 22, 18, "文档版本链",
         "当前正文 + 历史版本\n派生依赖可追溯\n恢复与检查点能力\n长期权威在这里",
         "#2DD4BF", "▩")
    card(ax, 76, 60, 20, 18, "知识与记忆索引",
         "上传分块与检索索引\n协作记忆条目\n巩固洞察（冷路径）\n按用户隔离检索",
         "#5EEAD4", "◉")

    # concurrency side
    card(ax, 76, 42, 21, 13, "冲突互斥控制",
         "同槽位写保护\n防并发覆盖\n支持重试/提示已占用",
         "#EA580C", "▩")
    arr(ax, 76, 55, 70, 55, "一致性保障", True, "#C2410C", (0, 0.6))

    container(ax, 2, 18, 55, 36, "权威持久化存储（事实源）", "#6D28D9", "#F5F3FF")
    ax.text(29.5, 48.5, "磁盘级可备份 · 重启可恢复 · 终态以这里为准", ha="center", fontsize=8, color="#5B21B6")
    card(ax, 5, 21, 24, 24, "关系型本地库（权威）",
         "用户账户与角色\n方案会话大包投影\n生成任务全量字段\n文档槽位与版本历史\n知识上传与分块正文\n索引：按用户 / 会话加速\n写序约定：先版本后投影",
         "#7C3AED", "▣")
    card(ax, 31, 21, 24, 24, "权威读写语义",
         "读取权威数据：恢复现场\n写入权威数据：版本落盘\n任务终态更新必须落库\n缓存失效不影响正确性\n备份=拷贝库文件\n服务化后再换远程库",
         "#8B5CF6", "◆")

    container(ax, 60, 18, 38, 22, "非可靠快照缓存", "#DB2777", "#FDF2F8")
    card(ax, 62, 20, 34, 16, "内存/远程快照层",
         "任务快照：加速重连首屏\n会话快照：降低权威库压力\n可丢失、可过期、可跳过\n未命中 → 回源权威库重建\n绝不单独承担幂等判定",
         "#EC4899", "⚡")

    arr(ax, 39, 58, 28, 45, "写入权威 / 版本落盘", False, "#6D28D9", (3, 0.3))
    arr(ax, 55, 58, 79, 40, "刷新快照（非权威）", True, "#DB2777", (-2, 0.3))
    arr(ax, 55, 28, 62, 28, "未命中回源", False, "#9D174D", (0, 0.55))
    arr(ax, 79, 18, 79, 12, "读取缓存快照", True, "#BE185D")
    arr(ax, 29, 18, 29, 12, "读取权威数据", False, "#6D28D9")

    ax.add_patch(FancyBboxPatch((2, 2), 96, 8.5, boxstyle="round,pad=0.15,rounding_size=0.5",
                                fc="white", ec="#CBD5E1"))
    ax.text(4, 9.2, "一致性三句话（面试口述）", fontsize=8.5, fontweight="bold", color="#0F172A", va="top")
    ax.text(4, 7.2,
            "1）执行中：任务记录是进度真相；2）完成后：文档版本链是正文权威，会话只是工作台投影；"
            "3）缓存只服务重连加速，丢了就回源。冲突互斥保护同槽位并发写，避免「两个优化互相覆盖」。",
            fontsize=7.5, color="#475569", va="top")
    return save(fig, "03_storage_consistency.png")


# ===================== PANEL 4: Infra + state machine =====================
def panel4():
    fig, ax = new_fig(24, 16)
    ax.text(50, 97.8, "HarnessPRD / Vibe Coding V3 · ④ 基础设施深潜 + 任务生命周期", ha="center",
            fontsize=15, fontweight="bold", color="#0F172A")
    ax.text(50, 95.3, "模型 / 检索 / 规范知识 / 事件总线 / 可降级策略 · 以及任务状态机流转",
            ha="center", fontsize=8.8, color="#64748B")

    container(ax, 2, 62, 96, 30, "⑤ 基础设施与外部依赖（可降级）", "#334155", "#F8FAFC")
    card(ax, 4, 64, 17.5, 23, "大模型服务",
         "多厂商统一接入\n写作偏低温度求稳\n澄清可稍活泼\n结构化修复近确定性\n预算预警或硬拦截\n可切演示模式",
         "#475569", "◎")
    card(ax, 23, 64, 17.5, 23, "向量检索与记忆",
         "语义召回\n长期记忆读写\n挂掉自动降级\n主流程不中断\n巩固洞察冷写入",
         "#64748B", "◈")
    card(ax, 42, 64, 17.5, 23, "混合检索能力",
         "关键词路 + 语义路\n排名融合更稳健\n跨知识集合检索\n引用片段回传\n空结果可区分原因",
         "#475569", "◇")
    card(ax, 61, 64, 17.5, 23, "技能规范知识包",
         "需求/接口/提示词规范\n模板与历史样例\n按产物类型注入\n组织风格可控\n变更走文件评审",
         "#64748B", "▦")
    card(ax, 80, 64, 16, 23, "进程内事件总线",
         "进度/阶段/审核事件\n异步推给订阅端\n无订阅者也继续落盘\n单进程阶段假设\n多实例需外置替换",
         "#475569", "▣")

    # degrade note
    ax.text(50, 59.5, "任一可选依赖不可用 → 自动降级并记录，不挡主交付（缓存跳过 / 检索退化为关键词 / 外联关闭）",
            ha="center", fontsize=8, color="#334155",
            bbox=dict(boxstyle="round,pad=0.35", fc="#E2E8F0", ec="#94A3B8"))

    # state machine like reference
    ax.text(50, 54.5, "生成任务生命周期状态机（业务语义，非代码）", ha="center",
            fontsize=11, fontweight="bold", color="#0F172A")

    # nodes
    pedestal_node(ax, 10, 40, "待执行", "已创建入队\n等待名额", "#3B82F6", "▤")
    pedestal_node(ax, 30, 40, "执行中", "后台协作生成\n草稿持续落盘", "#10B981", "▲")
    pedestal_node(ax, 50, 40, "待人审", "HITL 中断等待\n或断言强制再审", "#F59E0B", "◎")
    pedestal_node(ax, 70, 40, "已完成", "版本落盘成功\n可派生/导出", "#6366F1", "▢")
    pedestal_node(ax, 90, 40, "已失败/取消", "保留草稿\n可重新发起", "#EF4444", "✖")

    arr(ax, 14.5, 40, 25.5, 40, "获得飞行名额", False, "#2563EB", (0, 0.8))
    arr(ax, 34.5, 40, 45.5, 40, "进入审核闸口", False, "#D97706", (0, 0.8))
    arr(ax, 54.5, 40, 65.5, 40, "人审通过/超时放行", False, "#059669", (0, 0.8))
    arr(ax, 54.5, 36, 65.5, 36, "打回有限修订", True, "#CA8A04", (0, -0.9))
    # fail arcs
    arr(ax, 30, 33.5, 86, 33.5, "模型失败 / 服务中断 / 用户取消", True, "#DC2626", (0, -0.8))
    arr(ax, 70, 33.5, 86, 36.5, "导出前仍可回溯版本", False, "#4F46E5", (2, 0.2))

    # bottom deleted-like note for restart cleanup
    ax.add_patch(Ellipse((50, 18), 70, 8, fc="#FEE2E2", ec="#F87171", lw=1.3, alpha=0.9))
    ax.text(50, 19.5, "进程重启清理", ha="center", fontsize=9, fontweight="bold", color="#991B1B")
    ax.text(50, 16.8, "残留「执行中」任务降级为失败并提示服务中断；不支持静默续跑。已落盘草稿/版本仍可接手。",
            ha="center", fontsize=7.2, color="#7F1D1D")
    arr(ax, 30, 30.5, 40, 22.5, "崩溃/重启", True, "#DC2626")
    arr(ax, 50, 30.5, 50, 22.5, "崩溃/重启", True, "#DC2626")

    ax.add_patch(FancyBboxPatch((2, 2), 96, 8, boxstyle="round,pad=0.15,rounding_size=0.5",
                                fc="white", ec="#CBD5E1"))
    ax.text(4, 8.5, "深潜结论", fontsize=8.5, fontweight="bold", color="#0F172A", va="top")
    ax.text(4, 6.6,
            "底层真正稀缺的是模型配额与正确性，不是瞬时短请求吞吐。所以用飞行上限、预算、门禁、断言、HITL 管费用与质量；\n"
            "用权威库管可恢复资产；用可选中间件换体验，挂了就降级。演进到多实例时，先换事件总线与任务队列，再换远程库。",
            fontsize=7.4, color="#475569", va="top")
    return save(fig, "04_infra_lifecycle.png")


# ===================== PANEL 5: end-to-end swimlane =====================
def panel5():
    fig, ax = new_fig(24, 13)
    ax.text(50, 97, "HarnessPRD / Vibe Coding V3 · ⑤ 端到端主链路泳道（一张看懂）", ha="center",
            fontsize=15, fontweight="bold", color="#0F172A")

    rows = [
        (84, "#DBEAFE", "#1D4ED8", "用户 / 工作台",
         [("填表澄清", 8), ("提交生成", 24), ("看进度", 40), ("人审决策", 56), ("确认基线", 72), ("导出交付", 88)]),
        (68, "#DCFCE7", "#047857", "编排 / 门禁",
         [("鉴权隔离", 8), ("就绪门禁", 24), ("冲突检查", 40), ("发放名额", 56), ("基线校验", 72), ("允许派生", 88)]),
        (52, "#FFEDD5", "#C2410C", "执行 / 协作",
         [("启动执行", 8), ("检索取证", 24), ("起草正文", 40), ("评审修订", 56), ("断言收尾", 72), ("推送完成", 88)]),
        (36, "#EDE9FE", "#6D28D9", "权威存储",
         [("写任务行", 8), ("草稿落盘", 24), ("记评审", 40), ("版本落盘", 56), ("更新投影", 72), ("可回溯", 88)]),
        (20, "#FCE7F3", "#BE185D", "快照缓存",
         [("可跳过", 8), ("刷任务快照", 24), ("刷会话快照", 40), ("重连对齐", 56), ("过期淘汰", 72), ("回源重建", 88)]),
    ]
    for y, fill, border, name, steps in rows:
        ax.add_patch(FancyBboxPatch((2, y), 96, 12, boxstyle="round,pad=0.12,rounding_size=0.5",
                                    fc=fill, ec=border, lw=1.3))
        ax.text(4.2, y + 6, name, ha="left", va="center", fontsize=9, fontweight="bold", color=border)
        for label, x in steps:
            ax.add_patch(FancyBboxPatch((x - 5.5, y + 2.2), 12, 7.2,
                                        boxstyle="round,pad=0.1,rounding_size=0.45",
                                        fc="white", ec=border, lw=1.0))
            ax.text(x + 0.5, y + 5.8, label, ha="center", va="center", fontsize=7.2, color="#111827")
        # arrows between steps
        xs = [s[1] for s in steps]
        for i in range(len(xs) - 1):
            arr(ax, xs[i] + 6.5, y + 5.8, xs[i + 1] - 5.5, y + 5.8, "", False, border)

    # vertical sync notes
    ax.text(50, 14, "纵向含义：同一列近似同一时刻的跨层协作；虚线层（缓存）可缺席；权威层不可缺席。",
            ha="center", fontsize=8.5, color="#334155")
    ax.add_patch(FancyBboxPatch((2, 2), 96, 9, boxstyle="round,pad=0.15,rounding_size=0.5",
                                fc="white", ec="#CBD5E1"))
    ax.text(4, 9.5, "同步 vs 异步（看这一行就够）", fontsize=8.5, fontweight="bold", color="#0F172A", va="top")
    ax.text(4, 7.5,
            "同步：提交任务、门禁拦截、鉴权、人审回传、读取权威数据。  异步：后台执行、草稿落盘、事件进度推送、记忆巩固、快照刷新。\n"
            "HITL 是同步等待点嵌在异步任务里：任务仍占飞行名额，但执行器停在审核闸口，直到决策/超时。",
            fontsize=7.4, color="#475569", va="top")
    return save(fig, "05_e2e_swimlane.png")


def stitch(paths):
    imgs = [Image.open(p).convert("RGB") for p in paths]
    # normalize width
    max_w = max(im.width for im in imgs)
    resized = []
    for im in imgs:
        if im.width != max_w:
            nh = int(im.height * max_w / im.width)
            im = im.resize((max_w, nh), Image.Resampling.LANCZOS)
        resized.append(im)
    gap = 36
    total_h = sum(im.height for im in resized) + gap * (len(resized) + 1) + 120
    canvas = Image.new("RGB", (max_w + 80, total_h), (247, 248, 250))
    # title bar
    from PIL import ImageDraw, ImageFont
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype("msyh.ttc", 42)
        font2 = ImageFont.truetype("msyh.ttc", 22)
    except Exception:
        font = ImageFont.load_default()
        font2 = font
    draw.rectangle([0, 0, max_w + 80, 100], fill=(15, 23, 42))
    draw.text((40, 22), "HarnessPRD / Vibe Coding V3  系统架构总图（高清可放大）", fill="white", font=font)
    draw.text((40, 68), "五层分图拼接：接入编排 → 执行扩展 → 存储一致性 → 基础设施与生命周期 → 端到端泳道", fill=(148, 163, 184), font=font2)
    y = 120
    for im in resized:
        canvas.paste(im, (40, y))
        y += im.height + gap
    outs = [
        DESK / "HarnessPRD_V3_系统架构图_高清总览.png",
        ROOT / "docs" / "HarnessPRD_V3_系统架构图_高清总览.png",
        ROOT / "HarnessPRD_V3_系统架构图_高清总览.png",
    ]
    for o in outs:
        o.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(o, "PNG", optimize=True)
        print("stitched", o, canvas.size)
    return outs[0]


def main():
    paths = [panel1(), panel2(), panel3(), panel4(), panel5()]
    final = stitch(paths)
    print("DONE", final)


if __name__ == "__main__":
    main()
