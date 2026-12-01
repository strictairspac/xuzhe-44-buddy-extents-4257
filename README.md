# 裂帧天象馆·穹幕媒体片段库配块

基础设施 / 数据库 · 伙伴分配器连续区间分裂合并与碎片准入 · 小型纯后端服务

裂帧天象馆 8 人放映工程组在每日首场前将媒体片段放进固定大小的连续块库。旧流程依赖剩余容量表，无法区分空间用尽、连续块不足和向上取整造成的占用，归还一侧区间后也不清楚何时能接纳一条穹幕长片。

## 模块

1. 片段入库需求
2. 伙伴区间分裂分配
3. 退库与同伴合并
4. 碎片准入交接

## 核心机制

将 MiB 请求取整至页数并上调到最小二次幂，按区间层级优先与地址次序分裂，归还时用起点与块宽的异或找到伙伴并逐级合并。每次动作在 MySQL 事务内投影重建空闲和占用区间，逐页覆盖核验，并用逐页独立扫描比对下一笔申请的准入结论。

这是根区间为二次幂的连续块演练，最多 1024 页；介质、编码流与操作系统内存不在模型内。批次和演练结果持久化，重放映射只在当前数据库连接内有效。

## 启动

```bash
cp .env.example .env
docker compose up --build -d --wait
docker compose exec -T backend python -m scripts.seed_demo
```

API 网关 `http://127.0.0.1:18283`。直接后端端口为 `19283`，数据库端口为 `17783`。
查看 `/health`、`/api/profile` 和 `/openapi.json`。各端口默认仅监听本地回环地址。

| 服务 | 职责 |
|---|---|
| gateway | NGINX API 反向代理 |
| backend | Python 3.11、FastAPI、Pydantic、SQLAlchemy |
| worker | SQL 持久队列、业务执行和运行证据 |
| db | MySQL 8.0 / 输入、任务、证据和审计 |
| redis | Worker 心跳与依赖健康 |

## 演示权限

三个账户共用本地演示密码 `Xuzhe-lab-2026`。关闭 `SEED_DEMO` 后启动时跳过演示种子。
如需接入其他客户端，使用实际配置覆盖示例签名密钥及数据库口令。

| 账户 | 能力 |
|---|---|
| `viewer@demo.local` | 读取输入、任务和下载已完成证据 |
| `operator@demo.local` | 读取并提交输入和执行任务 |
| `admin@demo.local` | 以上权限及读取审计记录 |

## 业务交班剧本

1. 访问 `http://127.0.0.1:18283/health`，确认数据库与 worker 就绪。
2. POST `/api/auth/login` 取得操作员 JWT。随后的鉴权请求使用 `Authorization: Bearer <access_token>`。
3. GET `/api/batches` 获取交班样本 ID，再 GET `/api/batches/{id}` 读取输入和校验和。
4. POST `/api/batches` 保存这次交班快照，请求示例如下。
5. POST `/api/runs` 携带 `{"input_id":"<新批次 ID>"}` 创建后台执行。
6. GET `/api/runs/{id}` 直到状态为 `succeeded`。以 8 个 4 MiB 页模拟存储。释放的 4 个页彼此分开时先拒绝 13 MiB 片段，随后 `relocate` 把邻居搬进空块并让长片入库；再另起一批核对「腾不出位置就保持原样」。
7. GET `/api/runs/{id}/export` 下载 JSON。管理员可以从 `/api/audit` 查到创建、排队和完成记录。

```json
{
  "label": "交班验证",
  "data": {
    "arena_order": 3,
    "chunk_mib": 4,
    "actions": [
      {
        "action": "import",
        "clip_id": "SUN-A",
        "mib": 7
      },
      {
        "action": "import",
        "clip_id": "SUN-B",
        "mib": 8
      },
      {
        "action": "import",
        "clip_id": "MOON-C",
        "mib": 7
      },
      {
        "action": "import",
        "clip_id": "MOON-D",
        "mib": 8
      },
      {
        "action": "discard",
        "clip_id": "SUN-A"
      },
      {
        "action": "discard",
        "clip_id": "MOON-C"
      },
      {
        "action": "inspect",
        "clip_id": "METEOR",
        "mib": 13
      },
      {
        "action": "import",
        "clip_id": "METEOR",
        "mib": 13
      },
      {
        "action": "inspect",
        "clip_id": "METEOR",
        "mib": 13,
        "relocate": true
      },
      {
        "action": "relocate",
        "clip_id": "METEOR",
        "mib": 13
      },
      {
        "action": "import",
        "clip_id": "METEOR",
        "mib": 15
      },
      {
        "action": "discard",
        "clip_id": "MISSING"
      },
      {
        "action": "discard",
        "clip_id": "METEOR"
      },
      {
        "action": "discard",
        "clip_id": "SUN-B"
      },
      {
        "action": "discard",
        "clip_id": "MOON-D"
      },
      {
        "action": "inspect",
        "clip_id": "PANORAMA",
        "mib": 30
      }
    ]
  }
}
```

## 长片搬迁：卡在碎片上时挪一挪库里的片段

当一条穹幕长片因碎片无法入库（`import` 报 `fragmented`），放映组可以用 `relocate` 动作先搬动库中其他片段，再把长片放进来。规则如下。

- **在播片段原址不动。** 用 `air` 动作把片段标记为在播（`{"action":"air","clip_id":"SUN-B"}`，`playing:false` 可撤下）；在播片段保持原地址，永不参与搬迁。
- **每次只搬进当时空闲的合规块。** 每个被搬片段都落进一个按块宽对齐、二次幂大小、且在那一刻确实空闲的块；后一次搬迁可以使用前一次腾出的空间，但不能依赖更晚的搬迁。
- **最多搬两次。** 在所有能放下长片的排法里，取累计搬运页数最少的；页数相同则取搬迁次数少的，再按地址次序决胜。
- **逐页对账后一起生效。** 搬迁排法与长片入库先在副本上投影，写出的区间逐页核对地址与归属，通过后才整体替换库况；搬运与入库在同一事务内一起生效，生效前中断则恢复执行看到的仍是原库况。
- **腾不出位置就保持原样。** 最多两次搬迁仍凑不出合规块时不移动任何片段，结果里带 `relocation.reason` 说明原因（总空闲不足、在播片段无法搬迁、或排法用尽）。

动作一览：

| 动作 | 作用 |
|---|---|
| `import` | 常规入库；碎片时结论仍是 `fragmented`（不搬动任何片段） |
| `inspect` + `relocate:true` | 只预览搬迁排法，不改动库况 |
| `relocate` | 需要时先搬迁其他片段，再入库长片，二者一起生效 |
| `air` | 标记/撤销在播，不移动片段 |

`relocate` 成功时该步结果含 `relocation`（`moves`、`moved_pages`、`moves_used`）与 `reconciliation`（`pages_checked`、`matched`）。以 8 个 4 MiB 页、`SUN-B` 落在 2、`MOON-D` 落在 6 为例，13 MiB 长片需要 4 个连续页：

```json
{
  "label": "长片搬迁",
  "data": {
    "arena_order": 3,
    "chunk_mib": 4,
    "actions": [
      {"action": "import", "clip_id": "SUN-A", "mib": 7},
      {"action": "import", "clip_id": "SUN-B", "mib": 8},
      {"action": "import", "clip_id": "MOON-C", "mib": 7},
      {"action": "import", "clip_id": "MOON-D", "mib": 8},
      {"action": "discard", "clip_id": "SUN-A"},
      {"action": "discard", "clip_id": "MOON-C"},
      {"action": "import", "clip_id": "METEOR", "mib": 13},
      {"action": "inspect", "clip_id": "METEOR", "mib": 13, "relocate": true},
      {"action": "relocate", "clip_id": "METEOR", "mib": 13}
    ]
  }
}
```

第 7 步 `import` 得到 `fragmented`；第 8 步预览把 `SUN-B` 从页 2 搬到页 4（搬 2 页）；第 9 步据此把 `METEOR` 放到页 0..4 并让搬迁同时生效。若先把 `SUN-B` 标注在播，预览会改为搬动 `MOON-D`（从页 6 到页 0），长片随即落到页 4..8。

## 目录与配置

- `backend/src/domain/` 包含业务规格、输入、样本和机制实现；`relocation.py` 负责长片搬迁的排法与逐页对账。
- `backend/tests/` 覆盖分解合并、在播保护、最短搬运排法与生效中断复原。
- `backend/src/routes/`、`services/`、`repositories/` 对应接口、执行和存取。
- `backend/src/models.py` 定义用户、批次、任务、运行证据与审计表。
- `backend/src/constants.py` 和 OpenAPI 定义角色与运行状态。任务状态依次为 queued、running、succeeded 或 failed。
- `.env.example` 包含回环端口、数据库驱动、Redis 地址、JWT 与 seed 配置。
- 开发时可以用 `docker compose up -d --build backend worker` 单独迭代 Python 服务。BI 或其他下游可读取导出的 JSON。
- 停止并清除本次演示数据使用 `docker compose down -v --remove-orphans`。

## 许可证

本批项目使用 MIT License，见 LICENSE。
