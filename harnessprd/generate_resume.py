# -*- coding: utf-8 -*-
"""
生成《刘宏昊_AI全栈开发工程师_简历.docx》
依赖：pip install python-docx
"""
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

FONT = '微软雅黑'      # 如需宋体，改为 '宋体'
BODY = 10.0            # 正文字号（两页内可 9.5~10）
TITLE = 11.5           # 小节标题字号
CONTENT_W = 17.2       # 正文可用宽度(cm) = 21 - 1.9 - 1.9

doc = Document()

# ============ 页面设置 ============
sec = doc.sections[0]
sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
sec.top_margin, sec.bottom_margin = Cm(1.5), Cm(1.4)
sec.left_margin, sec.right_margin = Cm(1.9), Cm(1.9)

# ============ 默认样式（纯黑、无装饰） ============
normal = doc.styles['Normal']
normal.font.name = FONT
normal.font.size = Pt(BODY)
normal.font.color.rgb = RGBColor(0, 0, 0)
_rpr = normal.element.get_or_add_rPr()
_rf = _rpr.get_or_add_rFonts()
for _a in ('w:ascii', 'w:hAnsi', 'w:eastAsia', 'w:cs'):
    _rf.set(qn(_a), FONT)
normal.paragraph_format.space_before = Pt(0)
normal.paragraph_format.space_after = Pt(0)
normal.paragraph_format.line_spacing = 1.05


# ============ 工具函数 ============
def style_run(run, size=BODY, bold=False):
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = RGBColor(0, 0, 0)
    run.font.name = FONT
    rPr = run._element.get_or_add_rPr()
    rf = rPr.get_or_add_rFonts()
    for a in ('w:ascii', 'w:hAnsi', 'w:eastAsia', 'w:cs'):
        rf.set(qn(a), FONT)


def center(text, size, bold=False, before=0, after=0):
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pf.space_before, pf.space_after = Pt(before), Pt(after)
    pf.line_spacing = 1.0
    style_run(p.add_run(text), size, bold)
    return p


def section(text):
    """带黑色细分隔线的小节标题"""
    p = doc.add_paragraph()
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement('w:pBdr')
    bottom = OxmlElement('w:bottom')
    bottom.set(qn('w:val'), 'single')
    bottom.set(qn('w:sz'), '6')
    bottom.set(qn('w:space'), '2')
    bottom.set(qn('w:color'), '000000')
    pBdr.append(bottom)
    pPr.append(pBdr)
    pf = p.paragraph_format
    pf.space_before, pf.space_after = Pt(8), Pt(4)
    pf.line_spacing = 1.0
    style_run(p.add_run(text), TITLE, True)
    return p


def row(left_parts, right='', before=0, after=0):
    """左内容 + 右对齐日期"""
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.space_before, pf.space_after = Pt(before), Pt(after)
    pf.line_spacing = 1.05
    pf.tab_stops.add_tab_stop(Cm(CONTENT_W), WD_TAB_ALIGNMENT.RIGHT)
    for t, b in left_parts:
        style_run(p.add_run(t), BODY, b)
    if right:
        style_run(p.add_run('\t' + right), BODY, False)
    return p


def sub(text, before=3, after=0):
    """项目名 / 技能分组小标题（加粗）"""
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.space_before, pf.space_after = Pt(before), Pt(after)
    pf.line_spacing = 1.05
    style_run(p.add_run(text), BODY, True)
    return p


def bullet(label, text, left=0.36, before=0, after=0):
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.left_indent = Cm(left)
    pf.first_line_indent = Cm(-left)
    pf.space_before, pf.space_after = Pt(before), Pt(after)
    pf.line_spacing = 1.05
    style_run(p.add_run('• '), BODY)
    if label:
        style_run(p.add_run(label), BODY, True)
    style_run(p.add_run(text), BODY)
    return p


# ============ 个人信息 ============
center('刘宏昊', 18, True, after=2)
center('男 | 22岁 | 13234851787 | 3399056745@qq.com | 求职岗位：AI全栈开发工程师', BODY, after=0)

# ============ 教育经历 ============
section('教育经历')
row([('香港城市大学（QS 52）｜人工智能理学硕士', True)], '2026.09 – 2027.10')
row([('电子科技大学（985）｜计算机科学与技术（本科）', True)], '2022.09 – 2026.06')

# ============ 实习经历 ============
section('实习经历')
row([('快手（电商事业部）｜后端开发实习生', True)], '2025.02 – 2025.07')

sub('项目一：商家卖货排行榜')
bullet('项目背景：', '面向电商商家卖货榜单，支持城市、类目多维度查询；数仓离线计算数据，后端每日定时同步至 Redis，对外提供高并发查询接口。')
bullet('项目难点：', '① 定时同步海量数仓数据，需规避 Redis 集中写入压力，保障线上查询不受同步影响；② 多城市多类目维度，需设计合理 Redis Key 结构支撑高并发灵活查询；③ 数仓任务延迟/失败时设计回退策略，避免榜单页面空白并支持数据追溯；④ 高并发下做版本隔离，防止读写不同版本数据造成不一致。')
bullet('实现逻辑：', '① 定时拉取数仓数据并加随机延迟打散写入窗口，规避热点 Key 集中写；② 使用“日期+城市+类型+类目”分级 Redis Key 组织排行榜数据；③ 查询优先读取最新版本，无数据自动回退上一日数据，兜底 MySQL 查询；④ 以日期作为数据版本标识，新老版本 Key 隔离，实现无锁平滑切换。')
bullet('个人职责：', '独立负责该项目后端开发。')
bullet('项目结果：', '需求高质量按时上线，线上无明显 Bug。')
bullet('技术栈：', 'SpringBoot、gRPC、Redis、定时任务、MySQL')

sub('项目二：广告 Banner 配置平台')
bullet('项目背景：', '搭建广告 Banner 配置平台，支撑活动页面广告展示与直播间跳转；C 端查询流量高，支持人群包、标签定向过滤，对缓存架构与查询性能要求高。')
bullet('项目难点：', '① 运营配置变更经异步链路更新 Redis，需解决消息乱序、重复导致的展示不一致；② 设计 Redis 存储结构，支撑 Banner 增改、软删除、版本更新；③ 人群包定向查询性能优化；④ 消息丢失场景下 Redis 脏数据与数据丢失的兜底修复；⑤ C 端高 QPS 下设计多级缓存降低 Redis 压力；⑥ 防御缓存穿透、缓存雪崩并增加业务降级兜底。')
bullet('实现逻辑：', '① 运营端变更发送 Kafka 消息，消费端基于时间戳版本控制写入 Redis，避免乱序覆盖；② Banner 基础信息存于 Redis Hash，按业务维度设计 Key，支持软删除与版本迭代；③ 人群包分桶存储，利用 Set 集合实现 O(1) 命中判断；④ 定时从 MySQL 全量同步 Banner 数据，兜底消息丢失；⑤ 搭建 Guava 本地缓存 + Redis 二级缓存架构，优先读取本地缓存；⑥ 空值标记防穿透、TTL 增加随机偏移防雪崩，全部未命中返回空列表降级关闭广告。')
bullet('个人职责：', '独立负责该项目后端开发。')
bullet('项目结果：', '需求高质量按时上线，线上无明显 Bug。')
bullet('技术栈：', 'SpringBoot、gRPC、Redis、Kafka、MyBatis-Plus、Guava LocalCache、MySQL、定时任务')

# ============ 个人项目 ============
section('个人项目')
row([('HarnessPRD（Vibe Coding）｜对话式需求交付工作台', True)], '个人项目')

bullet('项目背景：', '面向“非研发提需求”与“AI 编程助手落地”之间的断层，搭建对话式 AI 需求工作台；通过表单与澄清对话沉淀需求摘要，生成可审核 PRD，基线确认后派生接口文档与 AI 编码提示词套件；支持人工审核、版本回溯、交付包导出；系统存在大量长耗时大模型生成任务，需兼顾流式交互、产物依赖约束与本地部署开箱即用。')
bullet('项目难点：', '① 澄清对话为低延迟流式交互，而 PRD/接口文档生成是数分钟长任务，用户会刷新重连，需区分会话交互与后台长任务，避免任务断线即终止；② 同一文档槽位的生成与优化不可并行覆盖，需实现任务冲突互斥、进度推送、断线后台续跑与刷新恢复；③ 会话镜像与多版本文档链需保证写入顺序、维护权威数据源并支持版本追溯恢复；④ 下游接口/提示词必须依赖确认后的需求基线，需服务端交付门禁，避免基于旧基线生成脏产物；⑤ 大模型调用成本高、输出不稳定，需结构质量门禁、技能包注入与 Token 预算检查控制无效调用；⑥ 单机本地部署需避免引入过重中间件，合理做技术选型并明确系统扩展边界。')
bullet('实现逻辑：', '① 澄清交互采用 SSE 同步流式；长耗时生成任务创建 GenerationJob 后台异步执行，客户端 SSE 订阅进度、重连对齐快照增量，断线任务后台持续运行；② generation_jobs 作为任务载体，同资源冲突组互斥，无客户端订阅仍持续执行并落草稿，进程内事件总线推送进度；③ 任务完成优先落文档版本链，再更新会话视图，元数据记录依赖版本用于链路追溯；④ 服务端前置门禁：生成下游产物强制校验需求基线已确认，PRD 修改自动清空基线状态并强制重新确认；⑤ PRD 流水线拆分为写作-评审-有限重写，增加结构化输出质量校验、业务技能包注入与 Token 预算拦截；⑥ FastAPI 协程后端 + SQLite 持久化 + 进程内事件总线，不依赖外部 MQ，适配本地单机运行并明确多实例扩展约束。')
bullet('V2 迭代重点：', '引入 LangGraph 实现多 Agent 编排与图内人在环（HITL）人工审核；增加 JWT 多用户隔离；WebSocket 推送任务进度；BM25 + 向量库双路 RAG 检索，Milvus 故障自动降级；全链路支持 Mock LLM 降级演示。')
bullet('个人职责：', '独立负责 V2 版本主链路完整设计与实现，包含任务生命周期管理、服务端门禁、人审编排、RAG 检索、降级策略、鉴权模块。')
bullet('项目结果：', '完成“需求澄清—PRD 生成—基线确认—派生接口与提示词—ZIP 导出”完整闭环；支持刷新重连与版本回溯；服务端门禁减少无效大模型调用，支持本地一键启动运行；实现多用户隔离、Agent 编排与全链路故障降级。')
bullet('技术栈：', 'FastAPI、Uvicorn、asyncio、Python、LangChain、LangGraph、JWT、SQLite、Redis、Milvus / Milvus-Lite、BM25、SSE、WebSocket、React、TypeScript、Vite')

# ============ 专业技能 ============
section('专业技能')
sub('AI 应用', before=2)
bullet('Agent 开发：', '熟悉 LangChain、LangGraph Agent 编排，了解 Function Calling、Skills 封装；具备有状态流程编排、图内人在环（HITL）、模型结构化输出、全链路异常降级实战经验；了解 Spring AI Alibaba。')
bullet('RAG 工程：', '掌握文档切块、向量化、BM25 + 向量双路混合检索、RRF 分数融合；拥有 Milvus 向量库实践与索引重建经验，具备检索链路降级容错经验。')
sub('语言与框架')
bullet('Python 开发：', '熟练 Python、FastAPI 服务开发，掌握分层设计、依赖注入；可完成 AI Agent、RAG 工具服务封装与前后端联调。')
bullet('Java 开发：', '熟悉 Java 集合、反射、IO、并发容器、锁、线程池、AQS；理解 JVM 类加载与 GC；熟练 Spring、SpringMVC、SpringBoot、MyBatis-Plus。')
sub('后端组件')
bullet('数据库：', '熟悉 MySQL 索引、事务、锁机制、SQL 调优；了解 PostgreSQL 基础建模。')
bullet('缓存：', '精通 Redis 各类数据结构与分布式锁；具备 Guava 本地缓存 + Redis 多级缓存架构、缓存故障防护实战经验。')
bullet('消息队列：', '熟悉 Kafka 异步通信与消息版本控制，能处理乱序、重复消息。')
bullet('计算机基础：', '数据结构、操作系统、计算机网络；熟练 Linux 基础操作。')

# ============ 输出 ============
out = '刘宏昊_AI全栈开发工程师_简历.docx'
doc.save(out)
print('已生成：', out)
