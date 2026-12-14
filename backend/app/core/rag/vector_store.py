"""
向量存储：基于 SQLite 存储嵌入向量，numpy 实现余弦相似度检索

设计决策：
- 复用项目已有的 SQLite 技术栈，零新增数据库依赖
- 向量以 JSON 数组字符串存 blob，维度固定（text-embedding-v4 为 1024 维）
- 检索时加载全部向量到内存做余弦相似度（知识图谱节点规模小，完全够用）
- 每个用户独立数据文件，与知识图谱的用户隔离策略一致
- 增删改走 SQL，保持与 knowledge_graph.py 一致的风格
"""

import json
import logging
import sqlite3
import numpy as np
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class VectorStore:
    """
    SQLite 向量存储
    :param data_dir: 数据目录（rag 数据库所在目录）
    """

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "rag.db"
        # timeout/busy_timeout：多端同时写同一库时**等写锁**而不是立刻抛
        # "database is locked"。与 knowledge.db / conversations.db 同口径。
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=10000")
        self._create_tables()

    def _create_tables(self) -> None:
        with self._conn:
            self._conn.execute("""
                CREATE TABLE IF NOT EXISTS chunks (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    node_id    TEXT NOT NULL,
                    node_name  TEXT NOT NULL,
                    heading    TEXT DEFAULT '',
                    content    TEXT NOT NULL,
                    chunk_index INTEGER DEFAULT 0,
                    embedding  TEXT NOT NULL,
                    user_id    INTEGER NOT NULL,
                    created_at TEXT DEFAULT (datetime('now'))
                )
            """)
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_chunks_user_node ON chunks (user_id, node_id)"
            )

    def close(self) -> None:
        self._conn.close()

    # ────────────────────────────────────────────
    #  写入
    # ────────────────────────────────────────────

    def upsert_chunk(self, user_id: int, node_id: str, node_name: str,
                     heading: str, content: str, chunk_index: int,
                     embedding: list[float]) -> None:
        """插入单个片段及其向量"""
        with self._conn:
            self._conn.execute("""
                INSERT INTO chunks (node_id, node_name, heading, content,
                                    chunk_index, embedding, user_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                node_id, node_name, heading, content,
                chunk_index, json.dumps(embedding, ensure_ascii=False), user_id,
            ))

    def delete_node_chunks(self, user_id: int, node_id: str) -> int:
        """删除某节点的所有片段（节点更新/删除时调用）"""
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM chunks WHERE user_id = ? AND node_id = ?",
                (user_id, node_id),
            )
            return cur.rowcount

    def clear_user(self, user_id: int) -> int:
        """清空某用户的全部索引（重建时调用）"""
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM chunks WHERE user_id = ?", (user_id,)
            )
            return cur.rowcount

    def export_nodes_chunks(self, user_id: int, node_ids: list[str]) -> list[dict]:
        """只读批量导出指定图谱节点的全部向量分块（500 条分批 IN）。"""
        if not node_ids:
            return []
        out: list[dict] = []
        batch_size = 500
        for i in range(0, len(node_ids), batch_size):
            batch = [str(n) for n in node_ids[i:i + batch_size]]
            marks = ",".join("?" * len(batch))
            rows = self._conn.execute(
                f"SELECT node_id, node_name, heading, content, chunk_index, embedding "
                f"FROM chunks WHERE user_id = ? AND node_id IN ({marks}) "
                f"ORDER BY node_id ASC, chunk_index ASC, id ASC",
                [user_id, *batch],
            ).fetchall()
            for r in rows:
                out.append({
                    "node_id": str(r["node_id"]),
                    "node_name": r["node_name"] or "",
                    "heading": r["heading"] or "",
                    "content": r["content"],
                    "chunk_index": int(r["chunk_index"]),
                    "embedding": r["embedding"],
                })
        return out

    def import_chunks(self, user_id: int, rows: list[dict]) -> int:
        """单事务批量导入图谱向量分块（Fork 零嵌入克隆用），返回写入条数。"""
        if not rows:
            return 0
        payload = []
        for r in rows:
            emb = r["embedding"]
            emb_json = emb if isinstance(emb, str) else json.dumps(emb, ensure_ascii=False)
            payload.append((
                str(r["node_id"]),
                str(r.get("node_name") or ""),
                str(r.get("heading") or ""),
                r["content"],
                int(r.get("chunk_index") or 0),
                emb_json,
                user_id,
            ))
        with self._conn:
            self._conn.executemany(
                """
                INSERT INTO chunks (node_id, node_name, heading, content,
                                    chunk_index, embedding, user_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )
        return len(payload)

    # ────────────────────────────────────────────
    #  检索
    # ────────────────────────────────────────────

    def search(self, user_id: int, query_embedding: list[float],
               top_k: int = 5, node_ids: Optional[list[str]] = None) -> list[dict]:
        """
        余弦相似度检索，返回最相似的 top_k 个片段

        参数:
            user_id:         当前用户 ID
            query_embedding: 查询文本的嵌入向量
            top_k:           返回条数
            node_ids:        限定检索范围的图谱节点 ID 列表（None=全部；[]=直接返回空）

        返回:
            [{node_id, node_name, heading, content, score, ...}, ...] 按相似度降序
        """
        allowed_set: Optional[set[str]] = None
        if node_ids is not None:
            unique_ids = list(dict.fromkeys(str(n) for n in node_ids if n))
            if not unique_ids:
                return []
            if len(unique_ids) <= 500:
                marks = ",".join("?" * len(unique_ids))
                rows = self._conn.execute(
                    f"SELECT id, node_id, node_name, heading, content, chunk_index, embedding "
                    f"FROM chunks WHERE user_id = ? AND node_id IN ({marks})",
                    [user_id, *unique_ids],
                ).fetchall()
            else:
                allowed_set = set(unique_ids)
                rows = self._conn.execute(
                    "SELECT id, node_id, node_name, heading, content, chunk_index, embedding "
                    "FROM chunks WHERE user_id = ?",
                    (user_id,),
                ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id, node_id, node_name, heading, content, chunk_index, embedding "
                "FROM chunks WHERE user_id = ?",
                (user_id,),
            ).fetchall()

        if allowed_set is not None:
            rows = [r for r in rows if r["node_id"] in allowed_set]

        if not rows:
            return []

        q = np.asarray(query_embedding, dtype=np.float32)
        q_norm = np.linalg.norm(q)
        if q_norm == 0:
            return []

        scored = []
        skipped = 0
        for row in rows:
            try:
                vec = np.asarray(json.loads(row["embedding"]), dtype=np.float32)
            except (json.JSONDecodeError, TypeError):
                continue
            if vec.shape != q.shape:      # 维度不符（换嵌入模型未重建）→ 跳过，不抛错
                skipped += 1
                continue
            norm = np.linalg.norm(vec)
            if norm == 0:
                continue
            score = float(np.dot(q, vec) / (q_norm * norm))
            scored.append({
                "node_id": row["node_id"],
                "node_name": row["node_name"],
                "heading": row["heading"],
                "content": row["content"],
                # chunk_index 供混合检索拼融合主键（{node_id}#{chunk_index}），与 whoosh 路对齐
                "chunk_index": row["chunk_index"],
                "score": round(score, 4),
            })

        if skipped:
            logger.warning(
                "向量检索跳过 %d/%d 条维度不符的向量（查询 %d 维）：疑似换过嵌入模型，需重建索引",
                skipped, len(rows), q.shape[0],
            )

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:top_k]

    def count(self, user_id: int) -> int:
        """返回某用户的片段总数"""
        row = self._conn.execute(
            "SELECT COUNT(*) AS c FROM chunks WHERE user_id = ?", (user_id,)
        ).fetchone()
        return row["c"] if row else 0

    def count_for_nodes(self, user_id: int, node_ids: list[str]) -> int:
        """按节点集合统计片段数（500 条分批 IN；空列表直接返回 0）。"""
        unique_ids = list(dict.fromkeys(str(n) for n in (node_ids or []) if n))
        if not unique_ids:
            return 0
        total = 0
        for i in range(0, len(unique_ids), 500):
            batch = unique_ids[i:i + 500]
            marks = ",".join("?" * len(batch))
            row = self._conn.execute(
                f"SELECT COUNT(*) AS c FROM chunks WHERE user_id = ? AND node_id IN ({marks})",
                [user_id, *batch],
            ).fetchone()
            total += int(row["c"]) if row else 0
        return total
