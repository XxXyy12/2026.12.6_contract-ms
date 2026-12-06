# 合同管理系统 MVP（LangGraph 工作流）

合同上传/扫描接入 → OCR → 合同类型识别 → 字段模板加载 → 结构化提取 → 三类校验 → 带反馈重试 → 人工复核（interrupt）→ 归档索引的完整实现。

核心机制：**用 `ContractState`（共享小黑板）承载提取结果与校验错误；校验不通过时带错误反馈定向重提取，重试有上限，超限转人工。**

## 工作流

```mermaid
flowchart TD
    ingest[ingest 接入/哈希/去重] --> ocr[ocr 解析+质量门]
    ocr -->|质量达标| classify[classify 类型识别]
    ocr -->|两次仍不达标| human[human_review 人工]
    classify -->|低置信| human
    classify --> load[load_schema 加载模板]
    load --> extract[extract 结构化抽取]
    extract --> validate[validate 覆盖/证据/规则]
    validate -->|无错误| confidence[confidence 置信度]
    validate -->|有错误且 retry < max| retry[retry 定向重提取]
    retry --> validate
    validate -->|有错误且 retry >= max| human
    confidence -->|低置信| human
    confidence -->|达标| archive[archive 归档/索引/审计]
    human -->|拒绝| endNode[END]
    human -->|通过| archive
    human -->|缺模板| load
    archive --> endNode
```

节点职责、路由规则与代码约束见下文。

## 目录结构

```text
contract-ms/
├── .env.example
├── .gitignore
├── README.md
├── requirements.txt
├── pyproject.toml
├── docker-compose.yml
├── alembic.ini
├── app/
│   ├── main.py
│   ├── config.py
│   ├── api/                # files / contracts / review 路由 + deps
│   ├── core/               # security(RBAC/脱敏) / storage / audit / logging
│   ├── db/                 # session / models / migrations(Alembic)
│   ├── graph/              # state / builder / routers / checkpointer / nodes
│   ├── services/           # ocr / llm / schema / search / validation
│   ├── schemas/            # contract / field_schema
│   ├── static/index.html   # 业务界面：上传 / 结果 / 人工复核
│   └── workers/tasks.py    # Celery
├── schemas/contract_types/ # purchase.yaml / service.yaml
├── tests/                  # 状态合并、节点、路由闭环、整图测试
├── eval/golden_set/        # 原文 + 标注字段
└── scripts/
    ├── setup_env.sh
    └── eval_extraction.py
```

## 1. 环境搭建（虚拟环境 + 国内镜像）

前置：Python **3.11+**（推荐 3.11）。

### Linux / macOS

```bash
cd contract-ms
bash scripts/setup_env.sh
```

脚本等价内容：创建根目录 `.venv`、启用清华镜像、升级 pip、安装 `requirements.txt`。

### Windows（PowerShell）

```powershell
cd contract-ms
python3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple
python -m pip config set global.trusted-host pypi.tuna.tsinghua.edu.cn
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

> 若 PowerShell 禁止激活脚本：`Set-ExecutionPolicy -Scope Process Bypass`
> 若 `python3.11` 不在 PATH，把命令替换为本机 3.11 解释器绝对路径（例如 `C:\Users\PC\.local\bin\python3.11.exe`）。
> 本项目所有依赖都装在项目根目录 `.venv`，不会污染全局 Python。

### 备选镜像

```bash
# 阿里云
pip config set global.index-url https://mirrors.aliyun.com/pypi/simple/
# 腾讯云
pip config set global.index-url https://mirrors.cloud.tencent.com/pypi/simple/
# 临时使用
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 扫描版 PDF / 图片 OCR

工作流本身已支持扫描件：PDF 每页先取文本层，若有效字符少于 `OCR_MIN_PAGE_CHARS`，就用 PyMuPDF 按 `OCR_DPI` 栅格化后交给 OCR 引擎；质量门（空页率/乱码率/关键区域）不达标时，会自动提高 DPI + 调整 PSM 再试一次，仍失败才转人工。**现在还差本机安装 OCR 引擎**，二选一。

#### 方案 A：Tesseract（默认，推荐）

1. 下载安装 [UB-Mannheim Tesseract](https://github.com/UB-Mannheim/tesseract/wiki)（如 `tesseract-ocr-w64-setup-5.5.x.exe`），安装时勾选 **Additional language data → Chinese (Simplified)**，同时保留 English。
2. 若安装时没勾选中文包，下载 [chi_sim.traineddata](https://github.com/tesseract-ocr/tessdata_fast/raw/main/chi_sim.traineddata)，放入 `C:\Program Files\Tesseract-OCR\tessdata\`。
3. 验证：

   ```powershell
   tesseract --version
   tesseract --list-langs    # 应包含 chi_sim 与 eng
   ```

4. 配置 `.env`：

   ```bash
   OCR_ENGINE=tesseract
   OCR_LANG=chi_sim+eng
   OCR_DPI=300
   OCR_MIN_PAGE_CHARS=20
   # 未加入 PATH 时指定完整路径
   TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe
   ```

5. 重启 API，访问 `/health`，确认 `ocr.ok=true` 且 `ocr.langs` 含 `chi_sim`。

#### 方案 B：PaddleOCR（纯 pip，无需外部程序）

```bash
pip install "paddlepaddle==2.6.2" "paddleocr==2.8.1" -i https://pypi.tuna.tsinghua.edu.cn/simple
# .env
OCR_ENGINE=paddle
```

首次识别会自动下载检测/识别模型到用户目录 `~/.paddleocr`（约 20MB）。该方案依赖较多、体积较大（会引入 opencv/scipy 等），但与 Python 环境完全隔离在 `.venv` 内。

> 注意：`paddlepaddle==2.6.2` 要求 `protobuf<=3.20.2`，与 `onnxruntime` 的 `protobuf>=4` 冲突。本项目只用 PyMuPDF 的基础解析，不影响合同流程；如需 PyMuPDF 版面分析能力，请改用 Tesseract。

#### 验证扫描件是否生效

上传一个“扫描版”PDF（页面只有图片、没有文本层），然后看上传响应或归档 JSON：

- `ocr_quality.ocr_pages > 0` 或页级 `pages[i].ocr = true` 表示走了图片 OCR
- `ocr_attempts = 2` 表示触发了换参数重试
- `ocr_quality.passed = false` 会带原因转人工复核
- 若 PDF 有可复制文本但排版差，可调大 `OCR_MIN_PAGE_CHARS`（例如 50/100）强制走 OCR

## 2. 启动依赖服务

```bash
docker compose up -d          # PostgreSQL 5432 / Redis 6379 / MinIO 9000(9001 console)
cp .env.example .env          # Windows: Copy-Item .env.example .env
```

数据库建表（二选一）：

```bash
alembic upgrade head                    # 推荐
# 或保持 AUTO_CREATE_TABLES=true，应用启动时 create_all
```

启动 API：

```bash
uvicorn app.main:app --reload --port 8000
```

- 业务界面（上传 / 结果 / 人工复核 / 已识别文件）：http://localhost:8000/ui/
- 接口文档（Swagger）：http://localhost:8000/docs
- 系统状态：http://localhost:8000/health

> `/` 会重定向到 `/ui/`。页面为原生 HTML/JS，无需前端构建，适合演示与轻量使用。「已识别的文件」支持关键词搜索与历史结果查看；重复上传会自动展示此前的归档结果。

异步模式（可选）：`.env` 设置 `TASK_MODE=celery`，另开终端：

```bash
celery -A app.workers.tasks.celery_app worker -l info          # Linux/macOS
celery -A app.workers.tasks.celery_app worker -l info -P solo  # Windows
```

### 配置 LLM（OpenAI / DeepSeek / 兼容网关）

`.env.example` 只保留占位符；真实 Key 请写入 `.env`（已被 `.gitignore` 忽略，不会提交）。

```bash
# OpenAI（原生 JSON Schema）
LLM_MODEL=gpt-4o-mini
LLM_API_KEY=sk-xxxx
LLM_STRUCTURED_MODE=json_schema

# DeepSeek（thinking 模式不支持 tool_choice，需使用 json_mode）
LLM_MODEL=deepseek-flash
LLM_BASE_URL=https://api.deepseek.com
LLM_API_KEY=sk-xxxx
LLM_STRUCTURED_MODE=json_mode
```

`LLM_STRUCTURED_MODE` 说明：

| 取值 | 适用场景 |
| --- | --- |
| `json_schema` | OpenAI 原生 `response_format=json_schema` |
| `json_mode` | DeepSeek 等只支持 `response_format=json_object` 的网关 |
| `function_calling` | 支持 tool calling 且非 thinking 模式的模型 |

若第三方网关既不支持 JSON Schema 也不支持 tool calling，请使用 `json_mode`。

### 无外部依赖的降级模式（开箱即用）

不配置 `DATABASE_URL` / MinIO / LLM Key 时仍可跑通全流程，便于本地验收：

| 组件 | 缺失时行为 |
| --- | --- |
| PostgreSQL | 跳过落库；归档写入 `var/storage/archives/*.json`，检索/复核任务走本地 JSON 索引 |
| MinIO | 自动回退本地 `var/storage` |
| LLM Key | 使用别名/正则**启发式抽取**（`source=heuristic`）；配置 Key 后自动改为 `with_structured_output` |

> 生产环境请配置 PostgreSQL + PostgresSaver，否则进程重启后 `interrupt()` 挂起状态会丢失。

## 3. API 速查

鉴权：请求头 `X-API-Key`。开发默认 Key（见 `.env.example`）：`dev-admin-key` / `dev-reviewer-key` / `dev-viewer-key`。

```bash
# 上传合同并同步跑图
curl -X POST http://localhost:8000/api/files/upload \
  -H "X-API-Key: dev-reviewer-key" \
  -F "file=@eval/golden_set/purchase_001.txt"

# 扫描仪接入（等价上传）
curl -X POST http://localhost:8000/api/files/scan \
  -H "X-API-Key: dev-reviewer-key" -F "file=@scan.png"

# 待复核任务
curl -H "X-API-Key: dev-reviewer-key" http://localhost:8000/api/review/tasks

# 人工复核恢复（thread_id 来自上传响应 / interrupt payload）
curl -X POST http://localhost:8000/api/review/<thread_id>/resume \
  -H "X-API-Key: dev-reviewer-key" -H "Content-Type: application/json" \
  -d '{"action":"approve","fields":{"party_a":"北京星辰科技有限公司"},"comment":"已核对原件"}'

# 检索 / 详情 / 审计
curl -H "X-API-Key: dev-reviewer-key" "http://localhost:8000/api/contracts?q=星辰"
curl -H "X-API-Key: dev-reviewer-key" http://localhost:8000/api/contracts/<file_id>
curl -H "X-API-Key: dev-reviewer-key" http://localhost:8000/api/contracts/<file_id>/audit
```

上传响应包含：`file_id`、`thread_id`、`status`、每个字段的 `value/evidence_quote/page/confidence/source`、`validation_errors`、`audit_trail`，以及 `interrupt`（若转人工，含缺失字段与错误详情）。

## 4. State（共享小黑板）

定义见 [state.py](app/graph/state.py)：

| 字段 | 说明 |
| --- | --- |
| `file_id / filename / storage_key / file_hash` | 文件引用（大文件只存对象存储 key） |
| `raw_text / pages / ocr_quality` | 解析结果与质量指标（空页率/乱码率/关键区域） |
| `contract_type / schema / schema_version` | 类型识别与 YAML 字段模板 |
| `extracted` | `Annotated[dict, merge_dicts]`，每字段 `{value,evidence_quote,page,confidence,source,reason}` |
| `missing_fields / validation_errors` | 覆盖缺失 + 证据/规则错误 |
| `retry / max_retries` | 重试次数与上限（默认 2，`MAX_RETRIES` 可配） |
| `review_required / status` | 人工复核标记与流转状态 |
| `audit_trail` | `Annotated[List[dict], operator.add]`，节点/尝试次数/错误详情/模型与提示词版本 |

约束：节点统一 `def xxx_node(state) -> dict` 返回 partial dict；禁止原地修改 State；禁止全局变量传数据。

## 5. 校验与重试（核心）

`validate` 节点组合三个纯函数（`app/services/validation/`）：

1. **覆盖校验（防漏）**：schema 每个字段必须有结果，或显式 `null + reason`；否则进 `missing_fields`。
2. **证据回查（防错）**：`evidence_quote` 必须能在标注页原文精确/模糊命中（归一化后子串，相似度阈值 0.85）；串页、越界、缺失都记 `validation_errors`。
3. **规则校验**：类型/日期格式、日期先后（签订≤生效≤到期、服务期）、金额 > 0、币种枚举、合同编号格式、金额大小写一致、甲乙方名称一致。

路由（`route_after_validate`）：

1. 无错误且无缺失 → `confidence`
2. 有错误且 `retry < max_retries` → `retry`
3. 否则 → `human_review`

唯一回边是 `retry -> validate`；`retry` 只重提取出错/缺失字段，并把错误详情作为修复提示传给 LLM；`source=human` 字段永不被覆盖。

`confidence` 按必填字段加权：整体低于 `CONFIDENCE_THRESHOLD`（默认 0.75）或任一字段低于 `FIELD_CONFIDENCE_THRESHOLD`（默认 0.6）→ 人工复核。

LLM 调用全部使用 `with_structured_output(Pydantic)`（绑定方式由 `LLM_STRUCTURED_MODE` 控制）；解析失败抛出 `StructuredOutputError`，由节点转成 `llm_parse` 校验错误并进入重试链路。

### 新增 / 修改合同字段（无需改代码）

字段模板是唯一事实来源，新增字段只改 YAML：

1. 在 `schemas/contract_types/*.yaml` 的 `fields` 下增加字段（`name/label/type/required/description/aliases`）。
2. 提取 Prompt 的字段说明、Pydantic 结构化输出模型都由 YAML 动态生成，不需要修改 `llm_service.py`。
3. 前端中文名在 `app/static/index.html` 的 `FIELD_LABELS` 中补充；未配置时显示原始字段名。
4. 如需格式/跨字段校验，在 YAML 的 `rules` 或 `app/services/validation/rules.py` 中增加。
5. 字段默认建议设为 `required: false`：原文没有时模型返回 `null + reason`，不会阻塞归档。

当前 `purchase.yaml` / `service.yaml` 已包含信用代码、项目名称、生效条件、验收期限、知识产权归属、保密期限、违约金条款等字段。

## 6. 测试与评测

```bash
pytest -q
pytest tests/test_graph.py -k invalid_evidence -v   # 演示：证据缺失 → retry → 超限转人工 → 人工恢复归档
python scripts/eval_extraction.py --verbose
```

测试覆盖：

- `test_state.py`：`merge_dicts` 语义、`Annotated` reducer 的字段合并与审计追加
- `test_nodes/test_ocr.py`：质量门不达标时换参数重试一次、达标直通
- `test_nodes/test_extract.py`：结构化结果合并、结构化输出失败按校验失败处理
- `test_nodes/test_validate.py`：覆盖/证据/规则三类校验
- `test_nodes/test_retry.py`：定向重提取、人工字段保护、重试上限路由
- `test_graph.py`：正常归档、校验失败重试上限转人工并 resume 归档、OCR 失败人工拒绝结束

`eval_extraction.py` 在 `eval/golden_set` 上计算字段准确率与证据覆盖率；无 LLM Key 时走启发式，配置 Key 后自动评测真实抽取效果。

## 7. 安全与审计

- RBAC：`admin > reviewer > viewer`，写操作要求 `reviewer`；`viewer` 读取时敏感字段（甲乙方/金额/签署人）自动脱敏。
- 审计：每次接入/OCR/识别/加载模板/抽取/校验/重试/人工修改/归档都追加 `audit_trail`（含节点、尝试次数、错误详情、模型名、提示词版本、时间），并 best-effort 落 `audit_logs` 表。
- 归档文档：原文件存对象存储 `originals/<sha256>.<ext>`；结构化结果 + 审计 + 搜索文本写入 `archives/<file_id>.json`；PostgreSQL 存 Contract/Version/Field/ReviewTask/AuditLog 元数据与索引。

## 8. 已知边界

- Word 的物理分页无法可靠获取，`pages` 固定为 1 页；PDF/图片按真实页码。
- 旧版 `.doc` 需先转 `.docx`/PDF。
- Celery 模式下人工复核需要 API 与 worker 共用 PostgreSQL checkpointer（`DATABASE_URL`），否则内存状态不互通。
- 启发式抽取仅用于离线演示/测试，生产应配置 `LLM_API_KEY`（`LLM_BASE_URL` 可指向兼容 OpenAI 的网关；DeepSeek 请设置 `LLM_STRUCTURED_MODE=json_mode`）。
