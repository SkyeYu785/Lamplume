# Chroma 向量库迁移：改前 / 改后对比

## 一句话总结

- **改前**：向量和文本都放在 SQLite；检索时把整个知识库的向量读进内存拼成矩阵，任何一篇文档变化都会导致**整库重建**。
- **改后**：向量放在 Chroma（支持按文档 `upsert/delete`），SQLite 仍是主库（chunk 文本、父块、文档状态、评测数据）。向量层不再整库重建。
- **仍未解决**：BM25 依旧在内存里全量构建，真正把增量做完整还需要把 BM25 迁到 SQLite FTS5 或搜索引擎。

## 架构对比

```
改前：
  SQLite(chunks + embedding BLOB)
        │ 全量读取
        ▼
  进程内 matrix (n × dim) + BM25 倒排
        │
        ▼
  向量分 + BM25 分 → RRF → rerank → 过滤

改后（LAMPLUME_VECTOR_STORE=chroma）：
  SQLite(chunks 文本 / 父块 / 状态) ──► BM25 倒排（仍全量构建）─┐
  Chroma(child 向量 + metadata) ──topN 向量分───────────────────┴─► RRF → rerank → 过滤
```

## 差异明细

| 维度 | 改前（memory） | 改后（chroma） |
| --- | --- | --- |
| 向量存储 | SQLite `chunks.embedding` BLOB | Chroma collection（HNSW + metadata） |
| 检索时的进程内存 | 全量 `n × dim` 矩阵 | 不再持有矩阵，只保留 BM25 文本 |
| 文档变更 | `version + 1` → 下次查询整库重建向量 + BM25 | 只对该文档 `delete + upsert`；BM25 仍全量重建 |
| 首次查询开销 | 读全量 BLOB + 拼矩阵 + 分词 | 查 Chroma + 分词（BM25 仍主要开销） |
| 规模上限 | 暴力检索 O(n)，约十万级 | HNSW 近似检索，可到百万级（视内存/磁盘） |
| 召回 | 精确余弦 | ANN 近似（可调 `search_ef`） |
| 元数据过滤 | 只能走 SQL | Chroma `where`（当前已按 `kb_id` 隔离，可扩展 ACL/版本） |
| 运维 | 单个 SQLite 文件 | 多一份 Chroma 数据目录（或一个 Chroma 服务） |
| 一致性 | 单库事务 | 双写：SQLite 提交后再写 Chroma，需要重试/对账 |
| 多进程 | 每个进程各建一份 | 本地 persistent 仍是单写者；多 worker 需用 Chroma server |
| 依赖 | 无 | `chromadb`（可选 extra，`pip install "lamplume[chroma]"`） |
| 回滚 | — | 改回 `LAMPLUME_VECTOR_STORE=memory` 即可，SQLite 里向量一直都在 |

## 基准数据

条件：5,000 个 chunk、256 维、本机 SSD、rerank 关闭、单次运行。

| 指标 | memory | chroma |
| --- | --- | --- |
| BM25 + 元数据构建（首查） | 222 ms | 222 ms（相同，仍在内存） |
| 向量加载 + 查询（首查） | 26 ms | 54 ms |
| 查询（热） | 0.36 ms | 13 ms |
| 单文档变更后 | 重新加载全部 5,010 个向量：18 ms | 只写 10 个向量，查询 13 ms |
| 初始写入 5,000 个向量 | 0（SQLite 已有） | 2.3 s（一次性） |
| Top-10 重合度 | — | 8/10（HNSW 近似，`search_ef=100`） |

说明：

- 5,000 × 256 维的矩阵只有约 5MB，所以 memory 看起来不慢；到 **100,000 × 1024 维约 400MB**，全量读取和重建会从毫秒级升到秒级；
- Chroma 的查询延迟随规模增长更平缓，但小数据量下不如内存暴力检索；
- HNSW 是近似检索，重合度不是 100%；对召回要求高时把 `LAMPLUME_CHROMA_SEARCH_EF` 调大（如 200~400），用延迟换召回。

## 如何切换

```bash
pip install "lamplume[chroma]"

# 环境变量
LAMPLUME_VECTOR_STORE=chroma
LAMPLUME_CHROMA_PATH=chroma          # 相对 LAMPLUME_DATA_DIR
LAMPLUME_CHROMA_COLLECTION=lamplume_chunks
LAMPLUME_CHROMA_SEARCH_EF=100

# 把 SQLite 里已有的向量回填到 Chroma（可重复执行）
python scripts/migrate_vectors.py
```

重启服务后，`GET /v1/health` 会返回：

```json
"vector_store": {"provider": "chroma", "collection": "lamplume_chunks", "count": 63}
```

## 切换后新增的注意事项

1. **双写一致性**：ingestion 先提交 SQLite，再 `delete + upsert` Chroma。Chroma 失败时文档标记 `failed`，重解析即可重试；建议定期用脚本对账（SQLite 的 chunk id vs Chroma 的 id）。
2. **换 embedding 模型**：Chroma collection 的维度在创建时固定，换模型要新建 collection（或清空重建），不能混用。
3. **多进程**：本地 `PersistentClient` 不适合多个进程同时写；多 worker 部署请用 `LAMPLUME_CHROMA_URL` 连接 Chroma server。
4. **备份**：现在是 `data/lamplume.db` + `data/chroma/` 两份，备份/恢复要一起做。
5. **删除语义**：删除文档/知识库会同步删除向量；如果向量删除失败，孤儿向量不会影响检索（检索会按 SQLite 的 chunk id 过滤），但会占空间。
6. **BM25 仍是全量**：文档变更后第一次查询仍会重建 BM25；要彻底增量，下一步把 BM25 迁到 FTS5。

## 代码改动清单

| 文件 | 变化 |
| --- | --- |
| `lamplume/services/vector_store.py` | 新增 `MemoryVectorStore` / `ChromaVectorStore` / 工厂 |
| `lamplume/services/retrieval.py` | 向量分改由 store 查询；BM25 与父块仍来自 SQLite |
| `lamplume/services/ingestion.py` | 写 SQLite 后按文档同步 Chroma；删除文档时清理向量 |
| `lamplume/api/knowledge_bases.py` | 删除知识库时清理该库全部向量 |
| `lamplume/config.py` | `LAMPLUME_VECTOR_STORE` / `LAMPLUME_CHROMA_*` |
| `scripts/migrate_vectors.py` | 从 SQLite 回填 Chroma |
| `tests/test_vector_store.py` | 内存/Chroma 的写入、查询、删除、过滤测试 |
