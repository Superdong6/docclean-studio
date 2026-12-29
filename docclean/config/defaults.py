"""默认配置：类别、元数据模板、分段预设、分类规则。

所有可调项集中在此，便于扩展新类别而不改业务代码。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

APP_NAME = "文档净化工作台"
APP_ID = "DocCleanStudio"
APP_VERSION = "1.0.0"
ORGANIZATION = "DocCleanStudio"
# 配置结构版本：v2 将一次性的旧“默认内部”配置升级为“默认公开”。
SETTINGS_SCHEMA_VERSION = 2

# 密级：一位数字
SECURITY_LEVELS: dict[int, str] = {1: "公开", 2: "内部", 3: "秘密", 4: "机密"}
SENSITIVE_LEVELS = (2, 3, 4)

# 元数据字段模板：字段顺序即输出顺序（严格）
METADATA_TEMPLATES: dict[str, tuple[str, ...]] = {
    "policy": (
        "中文名称", "英文名称", "发布日期", "实施日期", "发布单位",
        "抄送单位", "适用范围", "引用标准", "密级", "文号",
    ),
    "law": (
        "中文名称", "英文名称", "发布日期", "实施日期", "发布单位",
        "修订状态", "适用范围", "引用标准", "密级",
    ),
    "standard": (
        "标准号", "中文名称", "英文名称", "发布日期", "实施日期", "发布单位",
        "提出单位", "归口单位", "起草单位", "主要起草人", "替代标准",
        "标准状态", "适用范围", "引用标准",
    ),
    # 规则文档只固定了方针政策/法律法规/标准规范三类元数据。其余类别按文档
    # 用途给出最小可用字段集：优先保留“标题 + 编写主体 + 日期 + 来源”等
    # 可追溯信息，再按类别补充适用范围、版本、密级、修订状态。字段仍由
    # METADATA_TEMPLATES 单一配置，用户可自行调整顺序或增删。
    "popular_science": ("标题", "作者/编写单位", "发布日期", "来源", "适用范围"),
    "plan": ("标题", "编制单位", "发布日期", "实施日期", "适用范围", "密级"),
    "emergency": ("标题", "编制单位", "发布日期", "实施日期", "适用范围",
                  "密级", "修订状态"),
    "case": ("标题", "作者/编写单位", "日期", "来源", "适用范围"),
    "tech_design": ("标题", "编制单位", "日期", "版本", "适用范围"),
    "summary": ("标题", "作者/编写单位", "日期", "来源"),
    "theory": ("标题", "作者/编写单位", "发布日期", "来源"),
    "manual": ("标题", "编制单位", "发布日期", "版本", "适用范围"),
    # 兜底模板：未知类别仍按普通文档处理。
    "generic": ("标题", "作者/编写单位", "日期", "来源"),
}

# 每个类别必须“有名有值或待核实”的字段（缺失即需人工复核）
REQUIRED_METADATA_FIELDS: dict[str, tuple[str, ...]] = {
    "policy": ("中文名称", "发布日期", "发布单位"),
    "law": ("中文名称", "发布日期", "发布单位"),
    "standard": ("标准号", "中文名称", "发布日期"),
    # 规则文档未给其余类别规定必填字段；标题是检索与命名的最低要求，
    # 其余字段允许留空并进入人工复核，不强行编造。
    "popular_science": ("标题",),
    "plan": ("标题",),
    "emergency": ("标题",),
    "case": ("标题",),
    "tech_design": ("标题",),
    "summary": ("标题",),
    "theory": ("标题",),
    "manual": ("标题",),
    "generic": ("标题",),
}

META_UNKNOWN = "待核实"


@dataclass(frozen=True)
class SegmentRule:
    """分段规则。require_keyword 对超过阈值段落强制关键词。"""

    target_chars: int = 500
    max_chars: int = 512
    min_chars_for_keyword: int = 20
    keyword_for_articles: bool = False   # 法规条文逐条加词（短条文也加）
    keyword_for_numbered: bool = True    # 独立编号条目逐条加词
    keyword_for_sub_items: bool = False  # a)/b)/c) 从属分点逐项加词
    description: str = ""


DEFAULT_SEGMENT_PRESETS: dict[str, dict] = {
    "unified_500": {
        "label": "统一 500 字（推荐）",
        "target_chars": 500,
        "max_chars": 512,
        "description": "所有文档类型统一按约 500 字、最多 512 字分段。",
    },
}


@dataclass(frozen=True)
class CategoryConfig:
    key: str
    code: str            # 默认分类标引号
    name: str
    domain: str          # 默认一级目录下的领域
    template: str        # 元数据模板 key
    preset: str = "unified_500"
    classify_hints: tuple[str, ...] = ()
    note: str = ""


CATEGORIES: tuple[CategoryConfig, ...] = (
    CategoryConfig("policy", "TD111", "方针政策", "方针政策", "policy",
                   classify_hints=("通知", "意见", "决定", "规划", "纲要", "办法", "细则")),
    CategoryConfig("law", "TD112", "法律法规", "法律法规", "law",
                   classify_hints=("法", "条例", "规定", "办法", "章程", "修正案", "决定")),
    CategoryConfig("standard", "TD811", "标准规范", "标准规范", "standard",
                   classify_hints=("GB", "GB/T", "DB", "CH", "标准", "规范", "规程")),
    CategoryConfig("popular_science", "TD135", "科普宣传", "科普宣传", "popular_science"),
    CategoryConfig("plan", "TD132", "实施方案", "实施方案", "plan"),
    CategoryConfig("emergency", "TD136", "应急预案", "应急预案", "emergency"),
    CategoryConfig("case", "TD137", "应用案例", "应用案例", "case"),
    CategoryConfig("tech_design", "TD131", "技术设计书", "技术设计书", "tech_design"),
    CategoryConfig("summary", "TD133", "工作总结", "工作总结", "summary"),
    CategoryConfig("theory", "TD141", "理论文献", "理论文献", "theory"),
    CategoryConfig("manual", "TD158", "操作手册", "操作手册", "manual"),
)

CATEGORY_BY_KEY: dict[str, CategoryConfig] = {c.key: c for c in CATEGORIES}

REGULATED_KEYS = ("policy", "law", "standard")

# 分类规则：命中标题/正文前部关键词越多得分越高
CLASSIFY_RULES: tuple[tuple[str, int, tuple[str, ...]], ...] = (
    ("law", 6, ("中华人民共和国", "本法", "本条例", "本章程", "第一条", "第二章")),
    ("standard", 8, ("GB/T", "GB ", "DB/T", "CH/T", "标准号", "ICS", "本文件规定了")),
    ("policy", 4, ("通知", "印发", "贯彻落实", "各省", "自治区", "直辖市", "抄送")),
    ("emergency", 5, ("应急预案", "演练", "响应级别", "应急指挥部")),
    ("plan", 5, ("实施方案", "工作目标", "重点任务", "保障措施", "进度安排")),
    ("manual", 4, ("操作手册", "使用说明", "安装步骤", "注意事项", "常见问题")),
    ("tech_design", 4, ("技术设计", "系统架构", "总体设计", "功能模块")),
    ("summary", 4, ("工作总结", "工作情况", "主要成效", "存在问题", "下一步")),
    ("case", 3, ("应用案例", "案例背景", "实施效果", "经验做法")),
    ("theory", 3, ("理论研究", "文献综述", "研究方法", "结论与展望")),
    ("popular_science", 2, ("科普", "简介", "通俗", "知识普及")),
)

# 官方核验来源（仅作为提醒链接，程序不自动抓取、不登录）
OFFICIAL_SOURCES: dict[str, list[dict]] = {
    "law": [
        {"name": "国家法律法规数据库", "url": "https://flk.npc.gov.cn/",
         "note": "用于人工核验法规现行有效性与修订状态"},
    ],
    "standard": [
        {"name": "全国标准信息公共服务平台", "url": "https://std.samr.gov.cn/",
         "note": "用于人工核验标准号、状态与替代关系"},
    ],
    "policy": [
        {"name": "中国政府网政策文件库", "url": "https://www.gov.cn/zhengce/",
         "note": "用于人工核验发布单位与文号"},
    ],
}


def default_settings() -> dict:
    """返回一份全新的默认配置（深拷贝）。"""

    return {
        "version": SETTINGS_SCHEMA_VERSION,
        "general": {
            "output_dir": "",
            "offline_mode": False,
            "knowledge_base_mode": False,
            "kb_root_name": "西藏检索增强知识文档",
            "last_input_dir": "",
            "log_retention_days": 30,
        },
        "categories": {
            "segment_preset": "unified_500",
            "overrides": {},          # key -> {code/name/domain/preset/...}
            "classify_enabled": True,
        },
        "naming": {
            "code_map": {c.key: c.code for c in CATEGORIES},
            "security": 1,
            "max_name_chars": 50,
            "date_unknown": "00000000",
            "auto_confirm_unknown": False,
        },
        "mineru": {
            # official = mineru.net 精准解析 API；local_http = 参考同事服务的
            # MinerU HTTP 接口（POST /v1/tasks 或兼容旧版 /tasks）。默认保留官方云。
            "service": "official",
            "executable": "",      # 空=自动探测
            "kit_executable": "",
            "tier": "standard",
            "pages": "all",
            "timeout_sec": 1800,
            "retries": 1,
            "force_for_office": False,
            "extra_args": [],
            # 本地 HTTP MinerU 服务（同事项目的调用方式）：不要求 Token；
            # 自动探测 /v1/health 并使用 /v1/tasks，否则兼容 /tasks。
            "local": {
                "base_url": "http://127.0.0.1:8093",
                "timeout_sec": 1800,
                "poll_interval_sec": 5,
                "request_timeout_sec": 60,
                "retries": 1,
                "max_file_mb": 200,
            },
            # MinerU 精准解析 API：公开 Word/PDF（含旧版 DOC）共用云端路线并默认自动上传。
            "cloud": {
                "enabled": True,
                "base_url": "https://mineru.net",
                "model_version": "vlm",
                "language": "ch",
                "is_ocr": True,
                "enable_formula": True,
                "enable_table": True,
                "page_ranges": "",
                "extra_formats": [],
                "timeout_sec": 1800,
                "poll_interval_sec": 5,
                "request_timeout_sec": 120,
                "retries": 1,
                "max_file_mb": 200,
            },
        },
        # 模型服务选择：deepseek = 现有 DeepSeek Chat Completions；
        # local_qwen = 同事项目的 OpenAI 兼容本地千问（llama.cpp/vLLM 等）。
        "llm": {"provider": "deepseek"},
        "qwen": {
            "base_url": "http://127.0.0.1:18000/v1",
            "chat_path": "/chat/completions",
            "models_path": "/models",
            "model": "Qwen3.8-27B",
            "temperature": 0.0,
            "max_tokens": 10000,
            "timeout_sec": 240,
            "max_retries": 3,
            "context_tokens": 262144,
            "enable_thinking": False,
            # 同一份关键词分块/上下文长度配置与 DeepSeek 共用；这里保留在
            # settings.deepseek，Provider 切换不会改变规则指纹。
        },
        "deepseek": {
            "base_url": "https://api.deepseek.com",
            "chat_path": "/chat/completions",
            "model": "deepseek-flash",
            "temperature": 0.0,
            "max_tokens": 4096,
            "timeout_sec": 60,
            "max_retries": 2,
            "thinking": "disabled",
            "keyword_chunk_chars": 4500,
            "keyword_max_chunks": 0,
            "keyword_context_chars": 240,
            "key_source": "env",   # env | credman
            "verified_at": "",
            # 本地自设的“平价预算”提醒（不是 DeepSeek 官方档位/账单）。
            "usage_budget_cny": 20.0,
            "usage_budget_period": "monthly",  # daily | monthly | total
            "usage_warn_ratio": 0.8,
            "usage_offpeak_dates": [],  # 用户按官方公告填写的法定节假日 YYYY-MM-DD
        },
        "privacy": {
            "confirm_before_remote": True,
            "allow_remote_for_sensitive": False,
            "scan_credentials": True,
        },
        "official_sources": copy.deepcopy(OFFICIAL_SOURCES),
        "ui": {"theme": "light", "font_scale": 1.0},
    }


def segment_rule_for(category_key: str, settings: dict) -> SegmentRule:
    """按类别与全局预设返回最终分段规则。"""

    cat = CATEGORY_BY_KEY.get(category_key) or CATEGORY_BY_KEY["popular_science"]
    override = (settings.get("categories", {}).get("overrides") or {}).get(category_key, {})
    preset_key = override.get("preset") or settings.get("categories", {}).get(
        "segment_preset", "unified_500")
    preset = DEFAULT_SEGMENT_PRESETS.get(preset_key, DEFAULT_SEGMENT_PRESETS["unified_500"])
    is_regulated = category_key in REGULATED_KEYS
    # P1：所有类别统一“超过 512 字才触发分段”，不再保留 256 字等旧口径；
    # 清洗与质检读取同一个 SegmentRule，避免两套阈值。
    max_chars = 512
    target_chars = min(int(override.get("target_chars") or preset["target_chars"]),
                       max_chars)
    return SegmentRule(
        target_chars=target_chars,
        max_chars=max_chars,
        min_chars_for_keyword=int(override.get("min_chars_for_keyword") or 20),
        keyword_for_articles=is_regulated and category_key == "law",
        keyword_for_numbered=is_regulated or category_key not in ("popular_science",),
        keyword_for_sub_items=bool(override.get("keyword_for_sub_items", False)),
        description=preset.get("description", ""),
    )


def category_config(key: str, settings: dict) -> CategoryConfig:
    base = CATEGORY_BY_KEY.get(key) or CATEGORY_BY_KEY["popular_science"]
    override = (settings.get("categories", {}).get("overrides") or {}).get(key, {})
    return CategoryConfig(
        key=base.key,
        code=override.get("code") or settings.get("naming", {}).get("code_map", {}).get(
            base.key, base.code),
        name=override.get("name") or base.name,
        domain=override.get("domain") or base.domain,
        template=base.template,
        preset=override.get("preset") or settings.get("categories", {}).get(
            "segment_preset", "unified_500"),
        classify_hints=base.classify_hints,
        note=override.get("note", "") or base.note,
    )
