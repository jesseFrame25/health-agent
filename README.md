# Health Agent 智能健康助手

Health Agent 是一个在本机运行的中文健康记录与饮食问答应用。你可以说“今天一共喝了 1500 毫升水”，核对变更后保存，再问“昨天呢？”。也可以在不同饮食版块问同一个问题，查看助手分别参考了哪些资料。

项目用 **FastAPI** 提供接口，**Ollama** 在本机运行 DeepSeek，**LangChain Core** 封装工具，**BM25** 按关键词检索本地知识卡。应用和 SQLite 数据卷由 **Docker Compose** 管理，网页使用原生 HTML、CSS 和 JavaScript。

[快速启动](#快速启动) · [使用示例](#使用示例) · [系统架构](#系统架构) · [知识库](#知识库与检索) · [接口](#接口速查) · [测试](#测试与排错) · [数据管理](#数据管理)

> 本项目用于课程实践和日常习惯记录。模型可能误判意图或生成错误内容，不能替代医疗诊断、用药指导或个体营养评估。默认只在本机开放服务。

## 快速启动

以下步骤以 macOS 为例。安装并启动 [Docker Desktop](https://www.docker.com/products/docker-desktop/) 和 [Ollama](https://ollama.com/download)。应用容器通过 Docker Desktop 的主机地址访问 Ollama，无需在 Mac 上另装 Python 或 Node.js。

### 1. 获取项目

```bash
git clone https://github.com/jesseFrame25/health-agent.git
cd health-agent
```

如果已经下载并解压源码，直接进入包含 `compose.yaml` 的目录即可。

### 2. 准备模型

```bash
ollama pull deepseek-r1:8b
ollama list
```

若 Ollama 未启动，打开 Ollama 应用，或在单独的终端执行 `ollama serve`。只想体验手动记录、趋势图和本地知识卡时，可跳过模型这一步。

### 3. 启动应用

```bash
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:7860/api/health
```

返回 `{"ok":true}` 表示应用可以访问数据库。该检查不调用模型。打开 [健康助手](http://127.0.0.1:7860/) 注册本机账号，或查看 [交互式接口文档](http://127.0.0.1:7860/docs)。

邮箱只作为登录标识。密码长度为 8 至 128 个字符，应用不发送验证码，也不支持邮件找回密码。建议使用独立密码。登录会话有效期为 7 天。

## 使用示例

| 输入或操作 | 系统行为 |
| --- | --- |
| “今天一共喝了 1500 毫升，走了 8000 步” | 准备当天总量的变更草稿，确认后保存 |
| “又喝了 300 毫升水” | 在原有饮水量上追加。若原值是 1500 毫升，预览应显示 1800 毫升 |
| “今天喝了多少水？”再问“昨天呢？” | 用上一轮对话补充本次追问的含义 |
| “我这周平均走了多少步？” | 只统计最近 7 天内有记录的日期，零步计入平均值 |
| “每天大约消耗多少千卡？” | 用完整档案估算日均总消耗。缺少参数时提示补充 |
| “白米饭和绿豆哪个升糖快？” | 在糖友友好版检索食物分类和主食搭配资料，回答下方可查看来源 |

首页可以按北京时间补记最近 7 天的数据。手动表单会替换所选日期的整条记录，留空代表未记录。对话写入一次只处理一个日期，睡眠时长归入醒来当天。

### 五个饮食版块

五个版块共用当前账号的档案与每日记录，分别保存页面内的对话上下文。切换版块会改变检索排序和模型提示词。

| 版块 | `mode` 参数 | 资料与功能 |
| --- | --- | --- |
| 日常版 | `general` | 均衡膳食、老年营养、生活习惯调理 |
| 糖友友好版 | `diabetes` | 血糖生成指数（GI）、主食份量与搭配 |
| 儿童版 | `child` | 适龄饮食、清淡三餐、加餐选择 |
| 增肌版 | `muscle` | 蛋白质食物、训练恢复、成人运动补剂研究 |
| 减脂版 | `fatloss` | 饱腹感、钠钾来源、按食用量换算包装标签中的钠和钾 |

年龄按周岁手动更新。“亚健康调理”是用户自选的关注方向。家长代问时，儿童版会排除成人档案中的身体参数。若需为孩子独立保存记录，请使用另一账号。系统通过档案和关键词识别人群与风险，不能保证识别所有特殊情况。

[日均能耗计算](energy.py)参考[加拿大卫生部成人能量需要量估算公式](https://www.canada.ca/en/health-canada/services/food-nutrition/healthy-eating/dietary-reference-intakes/tables/equations-estimate-energy-requirement.html)，需要年龄、性别、身高、体重和日常活动量。未满 19 岁或标记孕哺期时停用。日均估算已包含日常活动，不能直接当作当天实测值。步行工具只估算平地步行的额外消耗。

## 系统架构

```mermaid
flowchart TD
    UI["浏览器：问题、版块、最近对话"] --> API["FastAPI 校验会话和请求"]
    API --> Plan["Ollama 选择工具并输出结构化参数"]
    Plan -->|记录请求| Draft["校验日期和数值，创建临时草稿"]
    Draft -->|确认保存| Check["复核会话、有效期和原记录"]
    Check --> DB[("SQLite 健康记录")]
    Plan -->|普通问答| Context["组装模型上下文"]
    KB["JSON 知识卡"] --> Search["BM25 检索与人群筛选"]
    Search --> Context
    DB -->|按需统计| Context
    Calc["Python 能耗估算"] -->|按需计算| Context
    Context --> LLM["DeepSeek 生成回答"]
    LLM -->|流式正文和来源| UI
```

### 智能体怎样调用工具

1. [planner.py](planner.py) 的 `choose_tool()` 用 JSON Schema 约束模型输出。模型可选择记录、统计、步行估算、日均能耗、资料检索或常规回答。
2. [main.py](main.py) 的 `events()` 根据工具名分派任务。写入请求由 [drafts.py](drafts.py) 创建草稿，用户确认前不会修改每日记录。
3. 草稿绑定用户和登录会话，10 分钟后失效。确认时，后端在同一事务内检查原值、写入记录并清理草稿。若其他页面已经修改同一天的数据，旧草稿会被拒绝。
4. 普通问答由 [agent.py](agent.py) 的 `prepare_messages()` 整理资料和工具结果，`generate()` 逐段转发模型的最终正文。

### 上下文怎样保存

[前端脚本](static/app.js) 中的 `remember()` 保留最近 3 轮已完成的问答，每轮回答最多保留前 350 个字符。选择工具时只使用上一轮问题和回答的前 200 个字符，生成正文时最多附带 3 轮问答。

`switchMode()` 使用内存中的 `Map` 隔离各版块对话。刷新网页或保存个人档案会清空对话，已确认的健康记录仍保存在 SQLite 中。

## 知识库与检索

项目使用 RAG（检索增强生成）。启动时，[diet.py](diet.py) 将 [5 张习惯卡](guides.json) 与 [19 张膳食卡](nutrition/) 合并，在内存里为 `keys` 字段建立 BM25 关键词索引。无需单独部署向量数据库。

以糖友友好版的“白米饭和绿豆哪个升糖快？”为例，检索器会匹配“糖”“米饭”“升糖”“绿豆”。随后执行以下步骤。

1. `audience()` 根据年龄、版块和问题判断适用人群，`applicable()` 排除不适用的资料。
2. `search_guides()` 在 BM25 分数上叠加版块和人群权重，最多返回 3 张相关卡片。即使工具选择器判断为常规问答，后端也会执行基础检索。
3. `prepare_messages()` 把标题和正文加入系统提示词。未命中时，模型可以用通用知识回答。页面列出的链接说明系统检索到了哪些材料，不能保证模型的每句话都有资料支持。

**扩充知识库**时，可以参考 [diabetes.json](nutrition/diabetes.json)。`title` 是标题，`keys` 用空格分隔检索词，`text` 保存摘要，`ref` 对应 [sources.json](nutrition/sources.json) 中的资料编号，`rule` 可指定人群限制。新增限制需要在 `applicable()` 中实现并补充测试。

当前索引只使用关键词。某个食物即使出现在正文中，如果没有加入关键词表，单独搜索时也可能漏检。修改知识卡后重新执行 `docker compose up -d --build --wait`。

## 接口速查

除健康检查和注册登录外，下列接口均需要当前用户的登录 Cookie。完整字段和校验条件见本机的 [FastAPI 接口文档](http://127.0.0.1:7860/docs)。

| 方法 | 路径 | 功能 |
| --- | --- | --- |
| GET | `/api/health` | 检查数据库连接 |
| POST | `/api/register`、`/api/login`、`/api/logout` | 注册、登录、注销 |
| GET / PUT | `/api/profile` | 读取或更新个人档案 |
| GET | `/api/week` | 查询最近 7 天的记录 |
| PUT | `/api/log/{day}` | 替换指定日期的记录，日期格式为 YYYY-MM-DD |
| GET | `/api/guides/{mode}` | 按版块和档案返回知识卡摘要 |
| POST | `/api/chat` | 提交问题，返回回答或记录草稿 |
| POST | `/api/chat/decision` | 用草稿编号和确认决定提交或取消 |

例如，登录后向 `POST /api/chat` 提交以下 JSON。

```json
{
  "question": "早餐怎么吃？",
  "mode": "muscle",
  "history": []
}
```

请求头加上 `Accept: application/x-ndjson` 后，服务端按行发送 JSON 事件。客户端依次处理 `status`（工具状态）、`delta`（正文片段）、`done`（来源或草稿）或 `error`（错误）。省略该请求头时返回单个 JSON 对象。

## 测试与排错

```bash
docker compose exec -T web python -m unittest -v
```

[自动化测试](test_app.py) 使用临时数据库和模拟模型响应，覆盖会话隔离、草稿确认、并发冲突、上下文、多版块检索、能耗计算和旧库迁移。测试通过后，仍需用真实模型检查自然语言问答效果。

| 现象 | 排查方法 |
| --- | --- |
| 页面打不开 | 执行 `docker compose ps` 和 `docker compose logs --tail 60 web`，检查容器状态及本机 7860 端口 |
| 能打开网页，聊天失败 | 确认 Ollama 已启动。运行 `ollama list` 检查模型名，访问 `http://127.0.0.1:11434/api/tags` 检查模型服务 |
| 修改代码或知识卡后页面无变化 | 默认镜像在构建时复制源码，重新运行 `docker compose up -d --build --wait` |
| 旧草稿提交失败 | 重新读取当天记录，检查是否已过期、已提交或已被另一页面修改 |

默认配置见 [compose.yaml](compose.yaml)。如需替换模型，可在项目根目录创建本地 `.env`，再重新启动应用。替代模型需要支持工具选择所用的结构化输出和流式聊天。

```dotenv
MODEL=deepseek-r1:8b
OLLAMA_URL=http://host.docker.internal:11434
```

## 数据管理

- 应用只绑定 `127.0.0.1:7860`。密码使用 Argon2id 哈希，登录会话使用 HttpOnly Cookie。SQLite 数据库文件本身没有加密。
- 数据保存在 Docker 卷 `jesse-health-agent_records`，容器内路径为 `/data/habits.db`。界面展示最近 7 天，历史记录仍留在卷内。多个副本使用相同 Compose 项目名时会共享该卷。
- 提问时，系统可能把近期对话、身体参数和相关健康记录发送到配置的模型地址。请只使用可信的模型服务。不要将数据库、备份、日志或本地配置提交到 Git。
- 从旧版升级时，应用自动增加缺失的档案字段。若需要认领旧版无账号的 `habits` 记录，先注册目标账号，再执行 `docker compose exec web python accounts.py`。导入前请核对邮箱，已存在的日期会跳过，成功后不能重复分配。

### 停止和移除

```bash
# 暂停服务，保留容器和数据
docker compose stop
# 恢复服务
docker compose start
# 移除容器和项目网络，保留数据卷
docker compose down
```

<details>
<summary>彻底卸载并删除健康记录（不可恢复）</summary>

以下操作会删除本项目数据卷中的全部账号、档案和健康记录。请先确认不再需要这些数据，或已完成备份。

```bash
docker compose down --volumes --rmi all
```

此命令不会删除本机源代码、Docker Desktop 或 Ollama 模型，也不会执行全局 Docker 清理。

</details>
