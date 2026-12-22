"""关键词生成与质量评估（本地规则 + 领域词表；可选远程建议）。"""

from __future__ import annotations

import re
from dataclasses import dataclass

NUMBERING_RE = re.compile(
    r"^\s*(?:第[一二三四五六七八九十百千0-9]+[章节条编部分篇]|"
    # 多级数字编号必须排在“7.”这类单级编号之前，否则 7.5.2 只会被吃掉“7.”。
    r"[A-Za-z]{1,3}[0-9]{0,3}(?:[.．][0-9]{1,3})+|"
    r"[0-9]{1,2}(?:\.[0-9]{1,3}){1,4}|"
    r"[0-9]{1,2}(?=\s)|"
    r"[（(]?[0-9一二三四五六七八九十]{1,3}[)）.、．]|"
    r"[①-⑳]|[a-zA-Z][)）])\s*")
KEYWORD_BAD_RE = re.compile(r"(第[一二三四五六七八九十百千0-9]+[章节条编部分篇]|^[0-9]+(?:\.[0-9]+)*$)")
STOP_WORDS = set("""
的 了 和 与 及 或 在 是 为 对 从 到 由 按 根据 关于 对于 以及 及其 并且 但是 因此 所以
一个 一种 我们 本 该 其 此 这 那 有 无 不 应 可 能 要 将 已 未 被 把 给 让 就 也 都
时 中 上 下 内 外 前 后 方面 情况 问题 工作 要求 有关 相关 进行 加强 提高 完善 推进
本法 制定 规定 应当 必须 可以 依照 为了 促进 保障 服务 建设 发展 经济 社会 国家 各级
人民政府 有关部门 县级以上 国务院 依照本法 本法规定
""".split())

# 这些片段不独立作为关键词（多为机构名/套话）
BAD_PHRASES = (
    "人民", "中华", "华人", "共和", "共和国", "中华人民共和国", "代表大会", "常务委员会",
    "常务委员", "委员会会议", "全国人民", "本法", "规定", "应当", "必须", "可以", "为了", "加强", "促进",
    "保障", "服务", "建设", "发展", "工作", "有关", "进行", "根据", "按照",
)
BAD_EDGE_CHARS = set("的了和与及为是在对从到由按把被将就也都而并且但因其此该本一有不无基否")
# 这些结尾多为跨词截断（如“单位和基”“预案是否”“上一级人”），不单独成词。
BAD_ENDINGS = ("民政府", "级人", "上人", "单位", "是否", "基")
INTRO_RE = re.compile(
    r"([\u4e00-\u9fff]{2,10}?(?:内容|事项|情形|要求|范围|程序|措施|责任|"
    r"标准|条件|方式|期限|机构|职责|对象|原则|目标|任务|保障|管理|监督|"
    r"处罚|奖励|附则))(?:主要)?(?:包括|如下|下列)")
GENERIC_PREFIXES = ("中华人民共和国", "国务院办公厅", "国务院", "应急预案",
                    "本办法", "本法", "本条例", "本规定")

# 领域词表：只收完整复合词，避免任意 n-gram 造成的跨词碎片。
# 词表可在不改变算法的情况下继续扩充；未命中的长段落走规则/兜底。
TERMS = frozenset("""
应急预案 总体应急预案 专项应急预案 部门应急预案 联合应急预案 巨灾应急预案
单位应急预案 基层应急预案 国家总体应急预案 地方应急预案
乡镇应急预案 村级应急预案 社区应急预案 应急预案体系 应急预案管理
应急预案编制 应急预案审批 应急预案备案 应急预案演练 应急预案评估
应急预案修订 应急预案培训 应急预案宣传 应急预案数据库
应急预案制修订工作计划 制修订工作计划 应急预案编制计划
预案分类 预案内容 分级预案 预案体系 预案管理 预案编制 预案审批
预案备案 预案演练 预案评估 预案修订 预案培训 预案宣传
立法目的 适用范围 术语定义 管理原则 基本原则 制定主体
管理体制 组织体系 组织指挥体系 组织指挥机制 职责分工 主体责任
监督责任 法律责任 工作机制 协调机制 联动机制 监测预警 信息报告
应急处置 应急响应 应急保障 应急救援 应急资源 应急队伍 应急演练
应急联动 风险评估 资源调查 案例分析 风险防控 恢复重建 应急准备
应急处置措施 应急响应措施 编制工作小组 编制依据 编制主体 编制计划
审批程序 备案管理 备案管理制度 发布实施 公开发布 社会公开
征求意见 专家论证 送审稿 送审材料 审核内容 审批印发 印发实施
演练评估 定期评估 修订程序 修订情形 修订建议 修订计划 经费保障
预算安排 指导监督 实施办法 保密规定 保密管理 解释权 施行日期
生效日期 实施日期 发布日期 数据管理 数据库管理 数据共享 信息化管理
教育培训 宣传教育 应急工作手册 工作手册 保障功能 重大活动保障
重大活动 重要目标保护 重要目标 基础设施 生命线工程
收文单位 印发通知 印发说明 组织编制 组织实施 组织协调
统筹协调 分类指导 分级负责 动态管理 统一规划 综合协调 预案衔接
信息通报 处置措施 人员疏散 物资装备 通信保障 交通运输 医学救援
慈善捐赠 灾害救助 秩序维护 标准规范 法律法规 行政法规 部门规章
地方性法规 规范性文件 政策文件 技术标准 应急预案演练评估
应急预案评估指导 应急预案管理职责 应急预案备案工作 应急预案编制工作
应急预案体系构成 联合制定 信息共享 值班值守 预警发布 应急指挥
地质灾害 地质灾害防治 地质灾害隐患 地质灾害现状 地质灾害趋势预测
灾害隐患 隐患点 风险区 重点防范区 一般防范区 灾害现状 发生情况 防治形势
趋势预测 降水影响 防治措施 巡查排查 包保责任 防治项目 避险搬迁 工程治理
排危除险 宣传培训 值班值守 信息报送 责任单位 工作目标 群测群防
气象风险预警 自动化监测 搬迁安置 资金保障 项目监管 竣工验收 后期管护
气象灾害 气象灾害防御 气象灾害防御工作 气象灾害防御规划 气象灾害监测
气象灾害预警 气象灾害风险评估 气象灾害风险区划 气象灾害防御设施 气象灾害防御体系
气象灾害防御机制 气象灾害防御责任 气象灾害防御知识 气象灾害防御宣传 气象灾害防御演练
气象灾害防御保障 气象灾害防御经费 气象灾害防御项目 气象灾害应急预案 气象灾害预警信息
气象灾害风险 气象灾害隐患 气象灾害防御重点单位 气象灾害敏感单位
气候可行性论证 人工影响天气 雷电防护 雷电防护装置 防雷装置 防雷安全
气象主管机构 气象台站 气象设施 气象探测 预报预警 预警信息发布 气象服务
气候资源 气候变化 干旱 暴雨 暴雪 寒潮 冰雹 霜冻 低温 高温 雷电 大风 沙尘暴 大雾 霾
衍生灾害 次生灾害 公益性事业 公益事业
生态保护补偿 生态保护补偿资金 生态环境保护总体规划 生态功能区划 生态环境分区管控
世界自然遗产地 世界自然遗产 湿地保护 湿地占用 湿地恢复 农业生态公共设施
农业废弃物 农村生活垃圾 农业面源污染 农村能源 资源化利用 畜禽养殖污染
循环经济 低碳经济 清洁生产 企业技术改造 生物多样性 水源涵养 水土流失
人文古迹 野生动物通道 矿山地质环境 矿山地质环境治理恢复基金 矿山地质环境保护
土地复垦 矿区生态修复 生态修复 环境保护设施验收 环保设施验收 验收报告
环境影响评价 排污许可 生态保护红线 自然保护地
""".split())

ACTION_TERMS = frozenset("""
联合应急预案 巨灾应急预案 基层应急预案 单位应急预案 保障功能 重大活动保障
重要目标保护 社会公开 征求意见 修订程序 修订建议 审批印发 备案抄送
备案管理制度 经费保障 指导监督 实施办法 保密规定 解释权 施行日期
审核内容 送审材料 编制依据 编制主体 组织实施 定期评估 演练评估
预案分类 预案内容 数据共享 数据库管理 教育培训 宣传教育 应急工作手册
编制工作小组 制修订工作计划 应急预案制修订工作计划 联合制定 组织编制
信息共享 值班值守 预警发布 应急指挥
""".split())
ACTION_TERMS = frozenset(t for t in ACTION_TERMS if t in TERMS)

GENERIC_TERMS = frozenset({"应急预案", "应急", "工作", "管理", "规定", "办法", "预案"})
BAD_TERMS = frozenset({
    "人民政府", "地方人民政府", "国务院应急管理部门", "应急管理部门",
    "居民委员会", "村民委员会", "基层组织", "企事业单位", "社会组织",
})
# 只描述文章结构或写作意图、不能作为检索词的泛化词。
BAD_KEYWORDS = frozenset({
    "发布信息", "发布说明", "主要内容", "基本情况", "相关规定", "其他规定",
    "工作职责", "保障措施", "公益事业定位", "立法目的依据", "条文内容",
    "情况说明", "内容概述", "文章结构",
})

TOPIC_SUFFIX_RE = re.compile(
    r"([\u4e00-\u9fff]{2,12}?(?:管理|编制|审批|备案|演练|评估|修订|培训|宣传|"
    r"保障|监督|建设|规划|体系|机制|程序|情形|内容|范围|职责|责任|措施|制度|"
    r"计划|方案|工作|办法|规定))")
DEFINITION_RE = re.compile(r"^([\u4e00-\u9fff]{2,12})(?:是|是指|侧重|主要)")

@dataclass
class KeywordResult:
    text: str
    confidence: float
    source: str          # heading | rule | term | table | image | fallback
    notes: str = ""


def strip_numbering(text: str) -> str:
    out = NUMBERING_RE.sub("", text or "", count=1).strip()
    return out or (text or "").strip()


def anchor_key(text: str, length: int = 20) -> str:
    """把段落开头归一化为定位键，供远程关键词锚点匹配。"""
    compact = re.sub(r"\s+", "", text or "")
    compact = re.sub(r"^[#>*_\-\s]+", "", compact)
    return compact[:length]


def keyword_quality(keyword: str, paragraph: str, heading: str = "") -> list[str]:
    """返回问题列表；空列表表示合格。"""

    issues: list[str] = []
    kw = (keyword or "").strip()
    if not kw:
        return ["缺少关键词"]
    if len(kw) > 24:
        issues.append("关键词过长（>24 字）")
    if re.search(r"第[一二三四五六七八九十百千0-9]+[章节条编部分篇]", kw):
        issues.append("关键词包含章节编号")
    if re.match(r"^[0-9]+(?:\.[0-9]+)*$", kw) or NUMBERING_RE.match(kw):
        issues.append("关键词包含条文编号")
    if kw and paragraph:
        body = re.sub(r"\s+", "", paragraph)
        if body.startswith(re.sub(r"\s+", "", kw)) and len(kw) >= min(6, len(body)):
            issues.append("关键词照抄正文开头")
    if kw and kw == (heading or "").strip():
        issues.append("关键词与标题完全相同")
    if kw in BAD_KEYWORDS:
        issues.append("关键词空泛，不适合检索")
    return issues


# 这些词只表示通用的政府/生态主题，不能单独证明关键词说清了本段的具体事项。
# 去掉它们以后，模型关键词还必须留下能在本段原文找到的实词，才允许写入成果。
_SUMMARY_GENERIC_PARTS = (
    "生态环境", "生态保护", "环境保护", "生态文明", "生态", "环境",
    "各级人民政府", "人民政府", "各级政府", "行政主管部门", "主管部门",
    "自治州人民政府", "自治州", "州县两级", "州县", "行政区域", "各级政府",
    "人民政府", "有关部门", "相关部门", "政府", "部门", "机关", "企业", "公司",
    "单位", "个人", "公民", "法人", "其他组织", "组织",
    "职责", "责任", "义务", "工作", "管理", "监管", "监督", "规划", "措施",
    "规定", "制度", "机制", "体系", "建设", "发展", "原则", "政策", "要求",
    "行为", "活动", "程序", "办法", "情况", "问题", "方面", "范围", "适用",
    "主要内容", "基本情况", "相关", "其他", "有关", "综合", "全面", "区域",
    "加强", "严格", "科学", "依法", "促进", "推进", "实施", "实行", "开展",
    "建立", "健全", "完善", "落实", "支持", "鼓励", "进行", "推动", "保障",
    "提高", "统筹", "协调", "积极", "大力", "切实", "有效", "有序", "进一步",
    "长期", "社会", "经济", "发展", "利用", "治理", "预防", "防治",
)
_SUMMARY_ACTION_ONLY_RE = re.compile(
    r"^(?:科学|严格|组织|全面|统筹|积极|大力|切实|有效|依法|有序|进一步|加强|强化|推进|推动|落实|实施|开展|做好|完善|建立|健全|规范)?"
    r"(?:编制|规划|管理|保护|落实|实施|组织|推进|监督|治理|建设|工作|措施|规定)$")
_SUMMARY_ACTOR_TAIL_RE = re.compile(
    r"(?:人民政府|政府|部门|机关|企业|公司|单位|个人|公民|法人|组织)$")


def _evidence_compact(text: str) -> str:
    return re.sub(r"\s+", "", text or "").replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")


def summary_keyword_quality(keyword: str, paragraph: str, evidence: str = "",
                            gist: str = "", heading: str = "") -> list[str]:
    """校验模型给出的“要旨关键词”是否有原文依据且不是泛泛标签。

    keyword_quality 保留旧接口以兼容本地规则/历史测试；这里是模型关键词的额外准入
    条件。任何不满足的候选都不会写入 Markdown，而是带原因回传模型重试。
    """

    issues = list(keyword_quality(keyword, paragraph, heading))
    kw = (keyword or "").strip()
    if not kw:
        return issues
    if len(kw) < 4:
        issues.append("关键词过短（少于 4 字）")
    if len(kw) > 16:
        issues.append("关键词过长（超过 16 字）")
    if re.search(r"[，,。.；;：:！!？?（）()【】\[\]《》<>\"'\n]", kw):
        issues.append("关键词不得包含标点、引号或换行")
    if _SUMMARY_ACTION_ONLY_RE.match(kw):
        issues.append("关键词只有空泛动作，没有点出具体对象")
    if _SUMMARY_ACTOR_TAIL_RE.search(kw) and len(kw) <= 10:
        issues.append("关键词只写主体或单位，没有概括该段事项")

    clean_paragraph = _evidence_compact(paragraph)
    clean_gist = _evidence_compact(gist)
    ev = _evidence_compact(evidence)
    if len(clean_gist) < 6 or clean_gist == kw:
        issues.append("缺少对该段要旨的概括说明")
    if len(re.findall(r"[\u4e00-\u9fff]", ev)) < 4 or len(ev) < 4:
        issues.append("缺少足够的逐字原文证据")
    elif ev not in clean_paragraph:
        issues.append("原文证据不是该块正文的连续子串")

    # 去掉泛称后，至少要有一个具体实词（>=2 字）能在本段正文找到。
    remainder = kw
    for generic in sorted(_SUMMARY_GENERIC_PARTS, key=len, reverse=True):
        remainder = remainder.replace(generic, "")
    remainder = re.sub(r"[与和及、\s·]", "", remainder)
    concrete = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,}", remainder)
    if not concrete:
        issues.append("关键词只含主体或泛称，没有落到本段具体事项")
    elif not any(
        remainder[i:j] in clean_paragraph
        for i in range(len(remainder)) for j in range(i + 2, min(len(remainder), i + 10) + 1)
    ):
        issues.append("关键词的具体事项词在本段原文找不到依据")
    if kw and kw in BAD_KEYWORDS:
        issues.append("关键词空泛，不适合检索")
    return list(dict.fromkeys(issues))


def _bad_gram(gram: str) -> bool:
    if len(gram) < 2:
        return True
    if gram[0] in BAD_EDGE_CHARS or gram[-1] in BAD_EDGE_CHARS:
        return True
    if any(gram.endswith(x) for x in BAD_ENDINGS):
        return True
    for phrase in BAD_PHRASES:
        if phrase in gram and len(gram) <= len(phrase) + 3:
            return True
    return False


def _strip_generic_prefix(text: str) -> str:
    out = text
    changed = True
    while changed:
        changed = False
        for prefix in GENERIC_PREFIXES:
            if out.startswith(prefix) and len(out) > len(prefix) + 1:
                out = out[len(prefix):]
                changed = True
    return out


def _trim_edges(gram: str) -> str:
    while gram and gram[0] in BAD_EDGE_CHARS:
        gram = gram[1:]
    while gram and gram[-1] in BAD_EDGE_CHARS:
        gram = gram[:-1]
    return gram


def _term_candidates(clean: str) -> list[tuple[float, str]]:
    found: dict[str, int] = {}
    for term in TERMS:
        if term in BAD_TERMS:
            continue
        pos = clean.find(term)
        if pos >= 0:
            found[term] = pos
    # 去掉被更长命中词包含的短词，保留更长、更具体者。
    maximal: dict[str, int] = {}
    for term, pos in found.items():
        if any(other != term and term in other for other in found):
            continue
        maximal[term] = pos
    out: list[tuple[float, str]] = []
    for term, pos in maximal.items():
        score = len(term) * 1.2 + min(clean.count(term), 3) * 0.4
        score += 3.0 if term in ACTION_TERMS else 0.0
        score += 2.0 if pos < 20 else (1.0 if pos < 60 else 0.0)
        score -= 2.0 if term in GENERIC_TERMS else 0.0
        out.append((score, term))
    return out


def _rule_candidates(clean: str) -> list[tuple[float, str]]:
    rules: list[tuple[float, str]] = []
    if any(x in clean for x in ("制定本法", "制定本办法", "制定本条例")):
        rules.append((30.0, "立法目的"))
    if any(x in clean for x in ("本法所称", "本办法所称", "本条例所称")):
        rules.append((30.0, "术语定义"))
    if re.search(r"(?:适用本法|适用本办法|适用本条例|遵守本法|遵守本办法)", clean):
        rules.append((30.0, "适用范围"))
    if "负责解释" in clean:
        rules.append((30.0, "解释权"))
    if re.search(r"自[^，。；]{0,14}(?:施行|实施|生效)", clean):
        rules.append((30.0, "施行日期"))
    if re.search(r"备案[^。]{0,60}?抄送", clean):
        rules.append((28.0, "备案抄送"))
    elif re.search(r"审批[^。]{0,60}?印发", clean):
        rules.append((25.0, "审批印发"))
    if re.search(r"经费[^。]{0,60}?预算", clean) or re.search(r"经费[^。]{0,20}(?:保障|安排)", clean):
        rules.append((25.0, "经费保障"))
    if re.search(r"指导[^。]{0,30}?监督", clean):
        rules.append((25.0, "指导监督"))
    if "修订程序" in clean:
        rules.append((28.0, "修订程序"))
    elif re.search(r"修订[^。]{0,30}?情形", clean) or re.search(
            r"情形[^。]{0,30}?修订", clean):
        rules.append((25.0, "修订情形"))
    if "审核内容" in clean:
        rules.append((25.0, "审核内容"))
    if "审核" in clean and "建设项目" in clean:
        # 如“应当依法审核湿地重点保护区域内的建设项目”。
        # 比截首句更具体，也不依赖词表恰好出现连续的“湿地保护”。
        rules.append((27.0, "建设项目审核"))
    if re.search(r"由[^。]{0,50}?组织编制", clean):
        rules.append((20.0, "编制主体"))
    if "编制应急预案" in clean and re.search(r"风险评估|资源调查|案例分析", clean):
        rules.append((20.0, "编制依据"))
    if "应急预案分为" in clean or re.search(r"分为[^。]{0,20}两大类", clean):
        rules.append((20.0, "预案分类"))
    if re.search(r"(?:乡镇（街道）|村（社区）)应急预案", clean):
        rules.append((25.0, "基层应急预案"))
    if "数据库管理" in clean:
        rules.append((25.0, "数据库管理"))
    if "预案内容" in clean and "各有侧重" in clean:
        rules.append((25.0, "预案内容"))
    if "送审" in clean:
        rules.append((30.0, "送审材料"))
    elif "编制工作小组" in clean and "组成" in clean:
        rules.append((30.0, "编制工作小组"))
    if "征求意见" in clean and "送审" not in clean:
        rules.append((26.0, "征求意见"))
    if "向社会公开" in clean and "征求意见" not in clean:
        rules.append((25.0, "社会公开"))
    if any(x in clean for x in ("培训材料", "举办培训班", "进行培训")):
        rules.append((26.0, "教育培训"))
    if "广泛宣传" in clean or "宣传普及" in clean:
        rules.append((26.0, "宣传教育"))
    if "演练制度" in clean or "组织演练" in clean:
        rules.append((26.0, "应急演练"))
    if re.search(r"确需保密|保密[^。]{0,20}(?:规定|执行)", clean):
        rules.append((25.0, "保密规定"))
    if re.search(r"现印发给你们|请认真组织实施|请遵照执行", clean):
        rules.append((30.0, "印发通知"))
    if "现予公布" in clean or re.search(r"会议[^。]{0,12}通过", clean):
        # 通过/公布信息应检索到“公布施行”，而不是泛化的“发布信息”。
        rules.append((31.0, "公布施行"))
    if "公益事业" in clean:
        rules.append((28.0, "公益事业"))
    if ("重点防范区" in clean or "一般防范区" in clean) and "划分" in clean:
        rules.append((28.0, "防治区划"))
    if "工程治理项目" in clean or "工程治理工程" in clean:
        rules.append((27.0, "工程治理"))
    if "避险搬迁项目" in clean:
        rules.append((27.0, "避险搬迁"))
    if "群测群防" in clean or "自动化监测" in clean:
        rules.append((26.0, "监测预警"))
    if any(x in clean for x in ("宣传培训", "宣传动员", "举办培训", "开展培训")):
        rules.append((26.0, "宣传培训"))
    if "地震" in clean and "工程活动" in clean:
        rules.append((26.0, "地震影响"))
    return rules


def _definition_candidate(clean: str) -> tuple[float, str] | None:
    match = DEFINITION_RE.match(clean)
    if not match:
        return None
    candidate = match.group(1)
    if candidate in TERMS and candidate not in BAD_TERMS:
        return 22.0, candidate
    return None


_FALLBACK_LEAD_RE = re.compile(
    r"^(?:本条|本文|本文件|本标准|本规范|本规定|我国|我们|为了|根据|按照|"
    r"下列|以下|其中|同时|此外|因此|但是|如果|对于)+")
_FALLBACK_SPLIT_RE = re.compile(r"[的|了|是|在|和|与|及|或|等|中|上|下|内|外]")


def _extractive_phrase(clean: str) -> str:
    """本地兜底：从首句提取一个 2-12 字的主题短语，不用“内容概述”这类空话。"""

    clause = re.split(r"[，。；：]", clean, maxsplit=1)[0]
    clause = _FALLBACK_LEAD_RE.sub("", clause)
    best = ""
    for part in _FALLBACK_SPLIT_RE.split(clause):
        part = _trim_edges(part.strip())
        if 2 <= len(part) <= 12 and re.search(r"[\u4e00-\u9fff]", part) \
                and not _bad_gram(part) and len(part) > len(best):
            best = part
    return best


def _fallback_keyword(clean: str) -> tuple[float, str, str]:
    # 优先取“主要内容包括”前的名词短语；其次主题后缀；再从首句提取主题短语。
    intro = INTRO_RE.search(clean[:160])
    if intro:
        candidate = _trim_edges(_strip_generic_prefix(intro.group(1)))[:24]
        if len(candidate) >= 2 and not _bad_gram(candidate):
            return 18.0, candidate, "rule"
    for match in TOPIC_SUFFIX_RE.finditer(clean[:300]):
        candidate = _trim_edges(match.group(1))[:24]
        if 2 <= len(candidate) <= 12 and not _bad_gram(candidate):
            return 5.0, candidate, "term"
    candidate = _extractive_phrase(clean)
    if candidate:
        # 从首句硬切出来的短语不是可靠概括，标记为 fallback，供上层按需请求模型。
        return 4.0, candidate, "fallback"
    return 0.0, "", "none"


def suggest_keyword(text: str, *, heading: str = "", caption: str = "",
                    kind: str = "para", category: str = "generic",
                    avoid: set[str] | None = None) -> KeywordResult:
    """从标题/表名/图名优先取词，否则用领域词表和高置信规则选概括词。"""

    avoid = {x for x in (avoid or set()) if x}
    if kind == "table" and caption:
        return KeywordResult(strip_numbering(caption)[:24], 0.9, "table")
    if kind == "image" and caption:
        return KeywordResult(strip_numbering(caption)[:24], 0.85, "image")
    if heading:
        candidate = strip_numbering(heading)[:24].rstrip("。；;：:，,、 \t")
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", candidate or ""):
            candidate = ""
        if len(candidate) >= 2 and not _bad_gram(candidate) and candidate not in avoid:
            return KeywordResult(candidate, 0.75, "heading")

    clean = re.sub(r"\s+", "", text or "")
    if not clean:
        return KeywordResult("", 0.0, "fallback")

    candidates: list[tuple[float, str, str]] = []
    definition = _definition_candidate(clean)
    if definition:
        candidates.append((definition[0], definition[1], "rule"))
    for score, term in _term_candidates(clean):
        candidates.append((score, term, "term"))
    for score, rule in _rule_candidates(clean):
        candidates.append((score, rule, "rule"))
    if not candidates:
        score, fallback, source = _fallback_keyword(clean)
        candidates.append((score, fallback, source))

    # 同类得分时优先更具体的长词；同分再保留先出现的候选。
    candidates.sort(key=lambda item: (-item[0], -len(item[1])))
    for score, candidate, source in candidates:
        candidate = (candidate.strip() if source in ("rule", "term") else _trim_edges(candidate))[:24]
        if not candidate or candidate in avoid:
            continue
        if source not in ("rule", "term") and _bad_gram(candidate):
            continue
        if source not in ("rule", "term") and any(candidate.endswith(x) for x in BAD_ENDINGS):
            continue
        confidence = 0.75 if source == "rule" else (0.65 if source == "term" else 0.3)
        return KeywordResult(candidate, confidence, source)

    return KeywordResult("", 0.0, "fallback")
