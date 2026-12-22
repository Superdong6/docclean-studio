"""集中管理提示词与输出 JSON Schema（模型只能给结构化建议）。"""

from __future__ import annotations

SYSTEM_PROMPT = (
    "你是文档整理助手，只输出 JSON，不输出解释或 Markdown。"
    "你的建议将由本地程序校验后决定是否采用；不得改写、删减、补写或润色原文。"
)

CLASSIFY_SCHEMA = {
    "type": "object",
    "required": ["category", "confidence", "reason", "evidence"],
    "additionalProperties": False,
    "properties": {
        "category": {"type": "string", "enum": [
            "policy", "law", "standard", "popular_science", "implementation",
            "emergency", "case", "tech_design", "summary", "theory", "manual",
            "generic"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string", "maxLength": 200},
        "evidence": {"type": "array", "maxItems": 5, "items": {"type": "string", "maxLength": 120}},
    },
}

METADATA_SCHEMA = {
    "type": "object",
    "required": ["fields"],
    "additionalProperties": False,
    "properties": {
        "fields": {
            "type": "array",
            "maxItems": 20,
            "items": {
                "type": "object",
                "required": ["name", "value", "evidence", "confidence"],
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string", "maxLength": 20},
                    "value": {"type": "string", "maxLength": 300},
                    "evidence": {"type": "string", "maxLength": 200},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
            },
        }
    },
}

KEYWORD_SCHEMA = {
    "type": "object",
    "required": ["keywords"],
    "additionalProperties": False,
    "properties": {
        "keywords": {
            "type": "array",
            "maxItems": 200,
            "items": {
                "type": "object",
                "required": ["anchor", "keyword"],
                "additionalProperties": False,
                "properties": {
                    "anchor": {"type": "string", "maxLength": 60},
                    "keyword": {"type": "string", "maxLength": 30},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
            },
        }
    },
}

BLOCK_KEYWORD_SCHEMA = {
    "type": "object",
    "required": ["keywords"],
    "additionalProperties": False,
    "properties": {
        "keywords": {
            "type": "array",
            "maxItems": 60,
            "items": {
                "type": "object",
                "required": ["id", "keyword", "gist", "evidence"],
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "string", "maxLength": 40},
                    "keyword": {"type": "string", "maxLength": 30},
                    "gist": {"type": "string", "minLength": 4, "maxLength": 200},
                    "evidence": {"type": "string", "minLength": 4, "maxLength": 160},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
            },
        }
    },
}

TRANSLATE_SCHEMA = {
    "type": "object",
    "required": ["english_name"],
    "additionalProperties": False,
    "properties": {
        "english_name": {"type": "string", "maxLength": 200},
    },
}


ISSUE_SCHEMA = {
    "type": "object",
    "required": ["issues"],
    "additionalProperties": False,
    "properties": {
        "issues": {
            "type": "array",
            "maxItems": 30,
            "items": {
                "type": "object",
                "required": ["line_hint", "problem", "severity"],
                "additionalProperties": False,
                "properties": {
                    "line_hint": {"type": "string", "maxLength": 120},
                    "problem": {"type": "string", "maxLength": 200},
                    "severity": {"type": "string", "enum": ["low", "medium", "high"]},
                    "suggestion": {"type": "string", "maxLength": 200},
                },
            },
        }
    },
}


def classify_prompt(sample: str) -> str:
    return (
        "阅读下面的文档开头片段，判断文档类别。类别代码：policy=方针政策，law=法律法规，"
        "standard=标准规范，popular_science=科普宣传，implementation=实施方案，"
        "emergency=应急预案，case=应用案例，tech_design=技术设计书，summary=工作总结，"
        "theory=理论文献，manual=操作手册，generic=普通文档。"
        "只依据片段中可见的证据；证据不足时 confidence 低于 0.5。"
        "输出 JSON：{\"category\":\"law\",\"confidence\":0.9,\"reason\":\"…\","
        "\"evidence\":[\"第1行：…\"]}。片段如下：\n---\n" + sample[:6000] + "\n---"
    )


def metadata_prompt(sample: str, fields: list[str]) -> str:
    return (
        "从文档开头片段中抽取元数据候选。只允许这些字段：" + "、".join(fields) + "。"
        "必须为每个字段给出原文证据（第几行、原文短句）；原文没有就 value 留空字符串，"
        "evidence 说明“未找到”，confidence 填 0。不得推测、翻译或编造。"
        "输出 JSON：{\"fields\":[{\"name\":\"发布日期\",\"value\":\"2017-07-01\","
        "\"evidence\":\"第3行：2017年7月1日\",\"confidence\":0.95}]}。片段如下：\n---\n"
        + sample[:6000] + "\n---"
    )


def translate_prompt(title: str) -> str:
    return (
        "把下面的中文文档标题翻译成正式、简洁的英文名称。"
        "保留地名、机构名、法规类型和书名号中的正式名称；只翻译标题本身，"
        "不要添加解释、编号、副标题或原文没有的信息。"
        "只输出 JSON：{\"english_name\":\"…\"}。标题：\n" + title[:200]
    )


def keyword_prompt(chunk: str, context: str = "") -> str:
    ctx = ""
    if (context or "").strip():
        ctx = ("文档上下文（只用于理解主题和术语，不要为上下文本身生成关键词）：\n---\n"
               + context.strip()[:800] + "\n---\n")
    return (
        "你在为面向大模型的检索增强知识库生成“检索关键词”，不是写段落摘要。"
        "判断标准：用户或大模型会用哪些 2-12 个字的查询词，才能检索到这一段？"
        "逐段处理下面文本中的每一个正文段落（包括每一条文、每个独立编号条目）。"
        "每一段都必须返回一条关键词，不得只处理开头几段或跳过段落；"
        "不要为标题、目次、页码、页脚、网址、纯日期、表格/图片说明生成关键词。"
        "关键词应优先落在具体的对象、制度、行为、主体、灾害类型、管理环节、"
        "义务、禁止性规定、处罚或专业术语上，尽量使用原文中的专有名词和领域术语。"
        "不要只写“XX工作”“XX管理”“XX规定”而丢掉具体对象；"
        "例如应写“雷电防护装置”“预警信息发布”“气候可行性论证”“人工影响天气”，"
        "而不是“防雷工作”“预警管理”“气候工作”。"
        "不要使用只描述文章结构或写作意图的空泛词：发布信息、主要内容、基本情况、"
        "相关规定、其他规定、工作职责、保障措施、公益事业定位、立法目的依据、"
        "XX概述、XX定位、XX说明。"
        "如果段落是公布、通过或施行信息，用“条例公布施行”“施行日期”等检索词，"
        "不要用“发布信息”。"
        "关键词不得包含章节号、条号或列表编号；不得照抄首句、截取开头几个字或照抄标题；"
        "如果段落有明确小标题，关键词要体现标题与正文的共同主旨，但不要照抄标题。"
        "如果段落只是从属分点，可为同一主题的连续分点使用同一个概括词。"
        "每个段落只给一个关键词。anchor 必须从该段正文开头复制 20 个汉字"
        "（不足 20 个则复制全部，不含标题、条号和空白）用于定位。"
        "只输出 JSON："
        "{\"keywords\":[{\"anchor\":\"…\",\"keyword\":\"…\",\"confidence\":0.8}]}。"
        + ctx + "段落：\n---\n" + chunk[:12000] + "\n---"
    )


def block_keyword_prompt(blocks: list[dict], context: str = "",
                         feedback: list[str] | None = None) -> str:
    lines = []
    for block in blocks:
        heading = str(block.get("heading") or "").strip()
        text = str(block.get("text") or "").strip()
        lines.append(f'[id={block.get("id")}] 章节：{heading or "（无）"}\n{text}')
    ctx = ""
    if (context or "").strip():
        ctx = ("文档上下文（只用于理解主题和术语，不要为上下文本身生成关键词）：\n---\n"
               + context.strip()[:600] + "\n---\n")
    retry = ""
    if feedback:
        retry = (
            "\n上一次给出的下列候选没有通过本地证据校验，请只改写这些 id（其余 id 不要返回）：\n"
            + "\n".join(str(x)[:500] for x in feedback[:20])
        )
    return (
        "你是法律、政策和标准文档的关键词编辑。请为每个正文块重写一个能概括该段要旨的检索主题词。\n"
        "先完整读懂这一段：谁针对什么对象，建立了什么制度、提出了什么要求、禁止或鼓励什么。"
        "不要只看第一个词，也不要把相邻段落或章节标题当成这一段的主题。\n"
        "对每个列出的 id 只返回一个对象，字段如下：\n"
        "- gist：用 15-70 个字忠实概括该块要点的审核说明（不写回原文，不得编造）。"
        "多款内容时把主要义务或制度串起来，不要只复述开头。\n"
        "- keyword：概括整块主旨的规范主题短语，4-14 个汉字。"
        "优先把本段特定的对象/事项和管理行为、制度名称、禁止性义务或专业术语组合起来；"
        "其中至少有一个具体事项词必须能在该块正文找到。不能只复述主体、章节名或“保护/管理/工作/职责”等空泛后缀。\n"
        "- evidence：从该块正文直接复制一段连续的原文（8-60 字），必须能支撑上述关键词，"
        "逐字引用且不得拼接不相邻的句子；不得包含条号或你自己的概括。\n"
        "- confidence：0 到 1 的数字。\n"
        "正例：正文“应当建立生态环境变化情势的预警预报机制，定期发布生态环境质量公告” → "
        "keyword“生态环境预警与质量公告”，evidence“建立生态环境变化情势的预警预报机制，定期发布生态环境质量公告”。\n"
        "正例：正文要求将生态环境保护纳入规划并将资金纳入预算 → "
        "keyword“环境保护规划与经费保障”（只要能由原文支撑，不必与例词完全一致）。\n"
        "反例（不要写）：州县生态保护职责、州县协同保护、各级政府生态职责、自治州人民政府、"
        "生态保护加强措施、生态保护责任落实、组织实施、科学编制、社会发展规划、职责分工、"
        "主要内容、基本情况、相关规定。它们要么只写主体和空泛后缀，要么没有说出该段具体管什么事。\n"
        "如果该段确实只是制定目的、适用范围、术语定义、施行日期等，可用明确的“立法目的”“适用范围”"
        "“术语定义”“施行日期”等，不硬凑复杂词。\n"
        "关键词不得含章节号、条号、列表编号、引号、逗号或句号；不得照抄首句或照抄标题；"
        "不得把正文改写或补造事实。若同一块有多个并列主题，抓住主要制度并用“与/和/、”连接，不要写成一句摘要。\n"
        "每个输入 id 必须且只能出现一次，不得增加、合并或遗漏。只返回 JSON，不要 Markdown 代码围栏："
        '{"keywords":[{"id":"…","keyword":"…","gist":"…","evidence":"…","confidence":0.8}]}。'
        + retry + ctx + "待处理块：\n---\n" + "\n\n".join(lines)[:12000] + "\n---"
    )


def issue_prompt(chunk: str) -> str:
    return (
        "检查片段中的 OCR 疑点、表格错位、公式异常和可能的漏段。只标记可疑位置，"
        "不要改写原文。输出 JSON：{\"issues\":[{\"line_hint\":\"第12行\","
        "\"problem\":\"表格第2行少一列\",\"severity\":\"medium\","
        "\"suggestion\":\"对照原 PDF 第3页\"}]}。片段：\n---\n" + chunk[:6000] + "\n---"
    )
