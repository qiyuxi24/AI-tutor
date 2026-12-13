from pydantic import BaseModel, Field
from typing import List, Literal, Optional

# ================================================================
# 对话相关
# ================================================================

class ChatMessage(BaseModel):
    role: str    # "user" 或 "assistant"
    content: str

class ChatRequest(BaseModel):
    """前端发给后端的请求体（user_id 由 JWT token 提供，无需在请求体中传递）"""
    messages: List[ChatMessage] # 全部对话历史
    current_node: Optional[str] = None  # 当前教学位置的知识点 ID（可选）
    kb_node_ids: Optional[List[int]] = None  # 知识库上下文范围：选中的文件/文件夹节点 ID
    kb_node_name: Optional[str] = None       # 当前选中的知识库范围名称（用于提示词）
    # 用户选进输入框的**知识点**（图谱节点 ID）。与 kb_node_ids 是两个不同的东西：
    # kb_node_ids 是知识库文件节点（int，来源是他上传的资料），这里是图谱节点（str，
    # 来源是他自己的知识图谱）。两者都按"点名选中 = 整篇注入"处理，但取正文的出口不同。
    context_node_ids: Optional[List[str]] = None
    conv_id: Optional[str] = None            # 前端对话 ID：多端登录下按对话串行（不传 = 不串行）
    library_id: Optional[str] = None         # 当前知识库 ID（缺省可回落 X-Library-Id 头或老兼容模式）
    cross_library: bool = False              # True = 跨当前用户全部自有库联合检索（他人库强制关闭）

class ChatResponse(BaseModel):
    """后端返回给前端的响应体"""
    reply: str                      # AI 的回复
    graph_analysis: Optional[dict] = None  # 图谱更新分析结果（可选）


# ================================================================
# 知识图谱 CRUD 请求/响应模型
# ================================================================

# 关系类型
EdgeRelation = Literal['prerequisite', 'related', 'confusion', 'extension']


class CreateNodeRequest(BaseModel):
    """创建新节点的请求体（手动创建，ID 自动生成）"""
    name: str                           # 节点名称（必填）
    tags: List[str] = []                # 标签列表
    content: Optional[str] = None       # 初始 MD 内容（可选，默认使用模板）


class CreateNodeAIStyle(BaseModel):
    """AI function calling 创建节点的请求体（需指定 ID）"""
    id: str                             # 节点英文 ID
    name: str                           # 节点名称
    tags: List[str] = []                # 标签
    summary: str = ""                   # 摘要
    difficulty: int = 3                 # 难度 1-5
    estimated_minutes: int = 15         # 预估学习分钟数
    content: str = ""                   # MD 内容
    from_nodes: List[str] = []          # 前置节点 ID 列表
    added_by: str = "ai"                # 来源标记


class UpdateNodeInfoRequest(BaseModel):
    """更新节点基本信息的请求体（不涉及 MD 内容）"""
    name: Optional[str] = None          # 新名称
    tags: Optional[List[str]] = None    # 新标签列表
    expected_version: Optional[int] = None  # 可选乐观并发版本号


class UpdateNodeContentRequest(BaseModel):
    """更新节点 MD 内容的请求体"""
    content: str                        # MD 内容
    op: Literal['replace', 'append'] = 'replace'  # 操作类型


class UpdateMasteryRequest(BaseModel):
    """更新掌握程度的请求体"""
    mastery: int                        # 掌握度 0-100
    added_by: str = "ai"                # 来源


class CreateEdgeRequest(BaseModel):
    """创建新边的请求体"""
    from_: str = Field(alias='from')    # 源节点 ID（从请求 JSON 的 "from" 字段映射）
    to: str                             # 目标节点 ID
    relation: EdgeRelation = 'related'  # 关系类型
    label: str = ""                     # 关系说明文字


class UpdateEdgeRequest(BaseModel):
    """更新边的请求体"""
    relation: Optional[EdgeRelation] = None  # 新关系类型
    label: Optional[str] = None              # 新标签


class CreateEdgeRawRequest(BaseModel):
    """创建边的原始请求体（兼容 AI function calling 的任意字段传入）"""
    from_: str = Field(alias='from')
    to: str
    relation: str
    label: str = ""
    added_by: str = "ai"
    confidence: Optional[float] = None


# ================================================================
# 用户画像相关（结构化 v2）
# ================================================================

class ProfileBasic(BaseModel):
    """基本信息"""
    name: str = ""                      # 姓名/昵称
    age: str = ""                       # 年龄
    stage: str = ""                     # 年级/阶段


class ProfileLearning(BaseModel):
    """学习状态"""
    pace: str = ""                      # 学习节奏偏好
    weekly_hours: str = ""              # 每周学习时间


class ProfilePreferences(BaseModel):
    """性格与偏好"""
    personality: str = ""               # 性格特点
    teaching_style_like: str = ""       # 喜欢的教学方式
    teaching_style_avoid: str = ""      # 需要避免的方式
    usage_mode: Literal["personal", "commercial"] = "personal"  # 版权使用模式（采集合规，personal=个人/commercial=商用）
    # 悬浮球偏好（开关 / 默认展开 / 尺寸 / 角位 / 边距）。形状与校验的唯一来源 =
    # frontend/src/utils/floatingBall.js::normalizeBallPrefs，这里只做透传。
    # ⚠️ 必须显式声明：Pydantic v2 默认 extra='ignore'，少一行就会把该字段**静默丢掉**
    # （前端是乐观更新，看不出失败 → 表现为"设置里开了悬浮球，刷新就没了"）。
    floating_ball: Optional[dict] = None


class ProfileNote(BaseModel):
    """AI 观察笔记条目"""
    id: str = ""                        # 笔记 ID
    content: str = ""                   # 笔记内容
    created_at: str = ""                # 创建时间 ISO
    source: str = "ai"                  # 来源（ai / human）


class ProfileData(BaseModel):
    """完整结构化用户画像"""
    version: int = 2
    user_id: Optional[int] = None
    created_at: str = ""
    updated_at: str = ""
    basic: ProfileBasic = Field(default_factory=ProfileBasic)
    goals: List[str] = []               # 学习目标列表
    knowledge_background: str = ""      # 知识背景
    learning: ProfileLearning = Field(default_factory=ProfileLearning)
    preferences: ProfilePreferences = Field(default_factory=ProfilePreferences)
    ai_notes: List[ProfileNote] = []    # AI 观察笔记（带时间戳）


class ProfileResponse(BaseModel):
    """用户画像响应（Markdown 渲染 + 结构化数据 + 完整度）"""
    content: str                        # 渲染后的 Markdown 画像
    data: ProfileData                   # 结构化画像数据
    completeness: dict                  # {percent, filled, total, fields}


class ProfileUpdateRequest(BaseModel):
    """更新用户画像的请求体（兼容旧接口：Markdown 文本）"""
    content: Optional[str] = None       # Markdown 内容
    op: Literal['replace', 'append'] = 'replace'  # 操作类型


class ProfileDataUpdateRequest(BaseModel):
    """结构化更新用户画像的请求体（PATCH）"""
    data: ProfileData                   # 完整结构化画像数据


class ProfileNoteCreateRequest(BaseModel):
    """添加 AI 观察笔记的请求体"""
    content: str                        # 笔记内容


# ================================================================
# 学习路径推荐相关
# ================================================================

class DecomposeRequest(BaseModel):
    """问题拆解请求"""
    question: str                       # 用户原始问题

class DecomposeResponse(BaseModel):
    """问题拆解响应"""
    target: dict | None = None          # 目标节点 {id, name}
    nodes: list[dict] = []              # 所有知识点 [{id, name, tags}, ...]
    edges: list[dict] = []              # 依赖边 [{from, to, relation}, ...]
    created_nodes: list[str] = []       # 实际创建到图谱中的节点 ID 列表
    created_edges: int = 0              # 实际创建的边数量

class LearningPathResponse(BaseModel):
    """学习路径响应"""
    ordered_nodes: list[str] = []       # 拓扑排序后的节点 ID 列表
    nodes_detail: list[dict] = []       # 节点详情 [{id, name, mastery, difficulty, ...}, ...]
    root_nodes: list[str] = []          # 入度为 0 的根节点
    current_recommendation: str | None = None  # 推荐下一步学的节点 ID
    target_node: str | None = None      # 目标节点 ID（如果指定）

class NextToLearnResponse(BaseModel):
    """下一步学习推荐响应"""
    node_id: str | None = None          # 推荐节点 ID（全部已掌握则为 None）
    name: str = ""                      # 节点名称
    mastery: int = 0                    # 当前掌握度
    reason: str = ""                    # 推荐理由
