"""
RAG 管道：统一数据类型定义。

设计目标：让检索层（各 RagSource）与消费层（chat_service 注入点）解耦。
- 消费层只依赖统一的 RagHit / RagContext，不关心具体数据源。
- 各数据源（图谱 RAG / 上传知识库 / 未来网页检索）实现 RagSource 接口后注册进 pipeline。
"""

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class RagHit:
    """
    统一检索命中项。

    source:  来源标识（如 "graph" / "kb" / "web"），消费层可用它标注引用来源
    content: 命中片段正文（注入提示词的主体）
    score:   相关度分数（约 0~1，用于排序/过滤）
    heading: 片段标题/摘要（可选）
    path:    来源路径/定位信息（可选，如知识库文档目录路径、图谱节点名）
    metadata: 附加元数据（各源自有字段原样透传，消费层不依赖）
    """
    source: str
    content: str
    score: float = 0.0
    heading: str = ""
    path: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class RagContext:
    """
    一次检索请求的上下文。

    ⚠ 两个正交维度必须分清（曾混在一个字段里，是"上传资料对 LLM 不可见"的根因）：
    - `sources` = **选哪些源**（源选择）；None = 全部已注册源
    - `kb`      = **在哪些文件里找**（检索范围，仅知识库源消费）；None = 不限范围

    "某个源要不要参与"由源自己决定（`RagSource.should_query` 自证可用性），
    **不由**调用方漏传/传入某个字段决定 —— 否则调用方每写错一处，就静默关掉一个数据源。

    user_id:    用户 ID（每个用户数据隔离）
    query:      查询文本（通常是学生最新一条消息）
    top_k:      期望返回条数
    kb:         知识库**检索范围** {node_ids: [...], name: str} | None（None = 不限范围）
    sources:    参与本次检索的源名集合（None = 全部）；如 {"graph"} 表示只要图谱
    mode:       用途模式 "personal"（默认）/ "commercial"，商用模式源自行过滤非商用资料
    metadata:   附加上下文（如当前节点、教学模式等），供各源自行消费
    """
    user_id: int
    query: str
    top_k: int = 5
    kb: Optional[dict] = None
    sources: Optional[set[str]] = None
    mode: str = "personal"
    metadata: dict[str, Any] = field(default_factory=dict)
    # cross-lib-rag 扩展字段（默认全为向后兼容零值）
    actor_id: Optional[int] = None
    library_id: Optional[str] = None
    library_ids: Optional[list[str]] = None
    library_name_map: dict[str, str] = field(default_factory=dict)
    read_only: bool = False
