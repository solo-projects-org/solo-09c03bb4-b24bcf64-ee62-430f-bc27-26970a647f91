# 港务耗油核查 · 最少换班翻转分析

Flask + SQLite 的内网审计小工具：上传按时间排列、**最多 14 班**的 CSV 班报（每班含“现用 / 备选”两份**整份**日志，各自填报整数升的加注量与耗油量），录入实测期初/期末存量、舱容量、耗油限额。系统：

1. 按“上班末存量 + 加注量 − 耗油量”逐班续算，检查现用账是否闭合（班末存量不得越出 `[0, 舱容量]`，期末必须恰好等于实测期末存量）；
2. **现用账不闭合则不作超额比较、不做翻转搜索**，只列出越界 / 期末差异；
3. 现用账闭合时，结论口径为 `总耗油 > 限额 → 超额`，否则（含恰好相等）为未超额；
4. 枚举全部 `2^N`（`N≤14`，最多 16384）种“整份二选一”选单，只保留闭合账，找出使结论翻转且**换单数最少**的一套，列出所换班次、翻转后总耗油与逐班存量轨迹；找不到会明确说明；
5. 网页可把现用班报标记为“已核实”（SQLite 留痕，可撤销，撤销也记录时间）；已核实班次在所有方案中强制使用现用；
6. 历史方案入库；核实后，任何使用了这些班次备选的旧方案立即标记 **“已不可用”** 并列出冲突班次，不再作为可用方案展示；仍可用的旧方案会另外标注是否仍是当前最少换班最优解。
7. **单船交接账页（`/handover`）**：从已有核查里选航次，每个航次登记一次，可填写/更正期初、期末交接单号；先按**全部登记**核对重号（同号多期初/多期末 → 涉及航次全部“待查”），再查仅凭交接号形成的环（同样待查）；只汇总其余**现用账闭合**的航次，前后航次须交接号与实测存量都相同才接续，逐段列出航次顺序、实际总耗油与断开原因；原核查删除后交接登记保留为**缺档**，不计油耗、不跨档接续；改号保存成功立即按新登记分段，保存失败回滚并沿用原登记与汇总。页面自带“海宁轮”一键可试交接账。

---

## 一、用 Docker Compose 启动

```bash
docker compose up --build
```

启动后访问：

- <http://localhost:8000>
- <http://localhost:5000>（同样映射到容器 8000，照顾使用 Flask 默认端口习惯的检查方）

SQLite 数据库保存在命名卷 `audit-data` 的 `/data/audit.db`，容器内 `AUDIT_DB=/data/audit.db`。`docker-compose.yml` 自带 `/healthz` 健康检查。

> 若 8000/5000 被占用，改 `docker-compose.yml` 的 `ports` 左侧宿主机端口即可。

### 不用 Docker 的本地试跑

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

# 方式 A：gunicorn（与镜像内命令一致）
AUDIT_DB=./data/audit.db gunicorn -b 127.0.0.1:8000 wsgi:app

# 方式 B：Flask 自带服务器
python wsgi.py            # 监听 0.0.0.0:8000
# 或 flask --app app run --port 5000
```

跑测试：

```bash
.venv/bin/python -m pytest tests/ -q
```

---

## 二、30 秒试用路径（网页自带示例）

首页右侧“② 没有数据？先试这份班报” → **“一键载入并试跑”**，参数会自动填好：

- 期初 1000 L、期末 720 L、舱容 2000 L、限额 1650 L。

这份 5 班示例是专门设计的，演示效果：

| 操作 | 结果 |
| --- | --- |
| 载入后 | 现用账闭合；总耗油 **1780 L > 1650 L**，结论“耗油超额” |
| 点“枚举全部 32 种选单…” | **至少换 1 张：第 3 班 → 备选**；总耗油降到 **1630 L ≤ 1650 L**，结论翻转为“未超额” |
| 在第 3 班行点“标记已核实”（暂不重新搜索） | 旧方案 #1 立即显示灰色 **“已不可用”**，并注明“第 3 班现用班报已核实……” |
| 再次搜索 | 第 3 班被强制现用，新的最少方案为 **换 2 张：第 1、4 班**，总耗油同样为 1630 L；新方案标“当前可用·仍是最少换班最优解”，旧 #1 仍标“已不可用” |
| 再核实第 1 班后搜索 | 明确显示 **“找不到结论相反的闭合账”**；方案 #1、#2 均为“已不可用” |

另有“**现用账不闭合示例（4 班）**”一键载入：第 2 班现用班末存量 950 L 超过舱容量 800 L，页面只给不闭合诊断并写明“按规则不作比较”。

首页和导航栏都可下载 `sample_shifts.csv`（即 `app/assets/sample_shifts.csv`）。

---

## 三、CSV 格式

推荐 UTF-8（带 BOM 也可），每行一班、**按时间先后排列**，最多 14 行数据：

```csv
班次,时间,现用加注量,现用耗油量,备选加注量,备选耗油量
1,08:00,400,300,250,250
2,12:00,200,400,200,420
...
```

- 四个油量值都必须是**非负整数升**（小数、空值、负数会报具体行号错误）；
- `班次`、`时间` 列可选，仅用于展示；行顺序即时间顺序，程序不重新排序；
- 表头做了常见别名兼容：`cur_refuel/cur_consume/alt_refuel/alt_consume`、`current_* / active_* / alternative_*` 等中英文写法；
- 也兼容“现用/备选”长表（`班次,日志类型,加注量,耗油量`，每班两行）以及 4/5/6 列无表头位置兜底；
- 中文 Windows 导出的 GB18030/GBK 文件可自动解码。

---

## 四、核查口径与算法

对班次 `i=1..N`，设期初存量 `S0`，第 `i` 班整份选择 `x_i∈{现用,备选}`，对应加注 `R_i(x_i)`、耗油 `C_i(x_i)`：

```
S_i = S_{i-1} + R_i(x_i) − C_i(x_i)
闭合 ⇔ 对所有 i：0 ≤ S_i ≤ 舱容量，且 S_N = 实测期末存量
```

- 越下界报“小于 0”，越上界报“超过舱容量”，逐班列出；
- 期末不等时给出计算值 / 实测值 / 差值；
- 最优方案选择键为 `(换单数, 所换班次编号元组字典序)`，因此结果稳定可复现；同换单数的并列方案数也会展示；
- 已核实班次对应 bit 在枚举前直接屏蔽；
- 全部组合仅 `2^14=16384`，无需第三方求解器；整数参数走 `int` 快速运算，非整数参数用 `Decimal` 精确比较。14 班满配单次搜索实测约 **0.2 s**。

---

## 五、单船交接账（连续航次耗油合并）

顶部导航或首页蓝色横幅进入 **<http://localhost:8000/handover>**。

### 30 秒试用

打开 `/handover` → 点 **“⚓ 一键放入可试的交接账（海宁轮示例）”**（也可直接 `GET /handover/demo`）。
示例一次铺齐 13 个登记，核对结果为：

| 登记 | 场景 | 页面结果 |
| --- | --- | --- |
| V2601–V2603 | 交接号 HO-100/HO-200 相接，实测存量 900、850 一致 | **第 1 段，3 个航次，950 L**（400+250+300） |
| V2603 → V2604 | 都是 HO-300，但上期末 550 L ≠ 下期初 600 L | 红色断条“实测存量不一致”，另起 **第 2 段 V2604–V2605，650 L** |
| V2606、V2607 | 两个航次都把 DUP-1 填成期初号 | **待查 · 交接号重复**，不计油耗；该号的另一端持有航次也按“涉及航次”并查 |
| V2608、V2609 | CY-1/CY-2 互换，仅凭交接号成 2 环 | **待查 · 交接号成环**，不计油耗 |
| V2610–V2612 | MS-1/MS-2 相接，但中间 V2611 的核查在示例里被真删除 | V2611 标 **缺档**；V2610（120 L）、V2612（180 L）各成一段，**不跨过缺档合并** |
| V2613 | 现用账不闭合（班末 1000 L 超舱容 800 L，期末也不符） | 灰色阻断条，**油耗不计入汇总** |

顶部统计：可汇总 7 个航次、4 个段、待查 4 个，**可汇总实际总耗油合计 1,900 L**（950+650+120+180）。
在第 ④ 节任意一行改期初/期末号并“改号保存”，页面立即按新登记重新成链、分段、合计；
示例做了幂等保护，重复点击不会再造一套同号数据。

### 核对与分段口径（`app/handover.py`，纯逻辑、有单测）

1. 单号先 `strip()`，空白视为未填，不参与同号核对；
2. 在**全部 `handover_entries` 登记**范围内统计每个号码的期初数、期末数；
   某号期初数 >1 或期末数 >1 时，该号列为冲突号，**所有持有该号（期初或期末）的登记**都标 `pending_duplicate`；
3. 其余登记按“期末号 = 另一登记期初号”建有向图，标准路径跟踪查环（含期初=期末的自身环），
   环上登记标 `pending_cycle`；重号涉及者已先剔除，剩余图每号至多一个期初/期末持有，是若干条不相交链与环；
4. 非待查登记按号成链（登记 id 最小者决定多条链的展示顺序）；缺档/不闭合登记也保留在链中作为阻断节点；
5. 一条边只有在两端核查都存在 **且** `上一核查.final_stock == 下一核查.initial_stock`（`Decimal` 精确比较）时才可接续；
6. 段 = 连续的“可计入节点”（核查存在 + 非待查 + 现用账闭合）被可接续边串起的极大游程；
   段实际总耗油 = 各闭合现用账 `total_consume`（即各班现用耗油之和，与核查详情页同一 `evaluate_choices` 口径）；
7. 缺档、不闭合、存量不符都会在段间生成红/黄/灰色条带并写清断开原因；全部段合计即汇总数，可计入航次绝不重复或遗漏。

### 改号保存的原子性 / 失败沿用

`storage.update_handover_numbers()` 用**一条 UPDATE 同时写两个号并 commit**，出现 `sqlite3.Error` 立即 rollback。
路由先做长度校验（≤64 字符，超长返回 400/flash，不写库），保存成功后 PRG/JSON 返回最新分段；
任何保存异常都会回滚并用**已提交的旧数据**重建汇总，网页提示“保存失败，沿用原登记和汇总”，
JSON 接口返回 `ok:false, kept_previous:true` 与旧 `ledger`。有 monkeypatch 制造真实保存异常的测试兜底。

### 交接账相关路由 / API

| 方法 & 路径 | 作用 |
| --- | --- |
| `GET /handover` | 单船交接账页（支持 `?case_id=` 预选待登记核查） |
| `GET\|POST /handover/demo` | 一键生成上述海宁轮示例（幂等） |
| `POST /handover/register` | 网页表单：选核查 + 两个单号登记（每核查限一次） |
| `POST /handover/entries/<id>/numbers` | 网页表单：同时更正期初/期末号，失败沿用旧账 |
| `POST /handover/entries/<id>/unregister` | 移除交接登记（不删原核查） |
| `GET /api/handover` | 结构化核对结果：entries / pending / chains / segments / grand_total |
| `POST /api/handover/register` | JSON 登记 |
| `POST /api/handover/entries/<id>/numbers` | JSON 改号，成功返回新 `ledger`，失败返回 400/500 + 旧 `ledger` |

新增 SQLite 表 `handover_entries(case_id UNIQUE, case_name_snapshot, open_no, close_no, 时间戳)`，
**刻意不给 `case_id` 加外键 / `ON DELETE CASCADE`**：这是“删核查后登记保留为缺档”的关键；
名称在登记时快照，核查删除后仍可显示是哪条航次。

---

## 六、页面路由与 JSON API

页面（服务端渲染，无外部 CDN 依赖）：

| 方法 & 路径 | 作用 |
| --- | --- |
| `GET /` | 新建核查（参数 + 文件/粘贴文本）、示例、历史列表 |
| `GET /handover` | **单船交接账页**（登记/改号/分段汇总/待查缺档，详见第五节） |
| `POST /cases` | 上传 CSV 创建核查（表单） |
| `POST /cases/demo/<sample\|unclosed>` | 一键载入内置示例 |
| `GET /cases/<id>` | 核查详情：闭合检查、基准结论、班报/核实、搜索、旧方案 |
| `POST /cases/<id>/verify` | 标记/撤销核实（表单字段 `pos` 为 0 基序号，`action=verify\|unverify`） |
| `POST /cases/<id>/search` | 按当前核实状态搜索并保存方案 |
| `POST /cases/<id>/delete` | 删除核查 |
| `GET /samples/<key>.csv` | 下载示例 CSV |
| `GET /healthz` | 健康检查 |

JSON API：

```bash
# 无状态核算（不落库）；verified 为 1 基班次号
curl -s -X POST http://localhost:8000/api/analyze \
  -H 'Content-Type: application/json' \
  -d '{"initial_stock":1000,"final_stock":720,"capacity":2000,
       "fuel_limit":1650,"verified":[3],
       "csv_text":"班次,现用加注量,现用耗油量,备选加注量,备选耗油量\n..."}'

# 也可直接传结构化 shifts:
# {"initial_stock":..., "shifts":[{"cur_refuel":..,"cur_consume":..,
#   "alt_refuel":..,"alt_consume":..}], ...}
```

```text
GET  /api/cases
POST /api/cases                      # multipart：四参数 + csv_file；或 JSON csv_text/shifts
GET  /api/cases/<id>                 # 基准、当前最优、全部旧方案及 usability
POST /api/cases/<id>/verify          # JSON {"shift_no":3,"verified":true}
POST /api/cases/<id>/search
```

旧方案的可用性字段：`plans[].usability = {usable, conflicts, conflict_shift_nos}`；
`usable=false` 即“用了已核实班次的备选，不可继续显示为可用”。

---

## 七、代码结构与存储

```text
.
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── wsgi.py                     # gunicorn wsgi:app 入口
├── app/
│   ├── __init__.py             # create_app()、模块级 app、过滤器、建库
│   ├── core.py                 # CSV 解析、闭合核算、最少换班枚举（纯逻辑）
│   ├── handover.py             # 交接号重号/成环核对、缺档/存量分段与汇总（纯逻辑）
│   ├── handover_demo.py        # “海宁轮”一键可试交接账示例数据
│   ├── storage.py              # sqlite3：cases/shifts/verifications/plans/handover_entries
│   ├── routes.py               # 页面 + JSON API（含 /handover/*）
│   ├── sample_data.py
│   ├── assets/                 # 两份内置 CSV
│   ├── templates/              # base/index/case_detail/handover
│   └── static/style.css
└── tests/                      # 45 个 pytest 用例（核心 + 交接账纯逻辑 + Flask 端到端）
```

SQLite 表：

- `cases`：四个参数、原始文件名、最近一次搜索状态/结果 JSON；
- `shifts`：按 `pos` 保存每班现用/备选四个整数；
- `verifications`：核实记录，重复核实 upsert，撤销写 `revoked_at`（保留留痕）；
- `plans`：每次找到的方案（换班列表、总耗油、结论、完整结果 JSON），相同换班集合去重；
- `handover_entries`：单船交接账登记（`case_id UNIQUE`、名称快照、期初/期末交接号），**无外键级联**，原核查删除后行保留，LEFT JOIN 为 NULL 即“缺档”。

---

## 八、交付前核对与实测结果

**核对方式**：通读全部改动、`python -m compileall app wsgi.py`、跑 pytest、用与镜像相同的 gunicorn 命令起真实 HTTP 服务并用 curl 走完整网页/API 流程；另用 `html.parser` 校验交接账页标签闭合。

**实测环境**：Linux x86_64，Python 3.11.2，Flask 3.1.3，gunicorn 27.0.1，pytest 9.2.0（沙箱内无系统 pip，使用 `python -m venv --without-pip` + get-pip 引导的 `/workspace/.venv`；该目录不进镜像、已被 `.gitignore` 忽略）。

1. **单元/端到端测试：`45 passed`**（`pytest tests/ -q` 全绿，约 2 s）。其中原有 25 个核查用例全部保持通过；新增 **20 个**交接账用例：
   - `tests/test_handover.py`（10 个纯逻辑）：正常成链合计、同号但存量不符断段、多期初/多期末“涉及航次”全待查、2 环与自身环、环外航次不受影响、缺档阻断不跨越、不闭合剔除、空白号不判重、改号重新分段；
   - `tests/test_handover_web.py`（10 个端到端）：导航/空页、海宁轮示例整页与 JSON 断言（7 可汇总 / 4 段 `[950,650,120,180]` / 合计 1900 / 待查 6–9 / 缺档 11 / 不闭合 13）、每核查限登一次、网页与 JSON 改号重分段、monkeypatch 真实保存异常后 **旧号旧汇总不变**、超长 400 保留旧值、删核查后登记仍在且两段不合并、不闭合示例不计、移除登记不删核查、`GET /handover/demo` 与核查页跳转/预选。
   - 原有覆盖：示例基准闭合、1780 L 超额、最优解第 3 班 / 1630 L；核实后第 1、4 班；期末不符、越界、`comparable=false`；14 班上限、非整数行号、各种 CSV 兜底；反方向翻转；Flask 上传/API/方案失效等。
2. **真实 gunicorn + 临时 SQLite 的 curl 黑盒走查**（2 worker，端口 8011/8012）：
   - `GET /healthz → 200`，`/handover` 空态 200，首页横幅与导航 `/handover` 存在；
   - `GET /handover/demo` 302 后 `/handover → 200`，页面 grep 到 `1,900`、`950`、`650`、`第 1 段`…`第 4 段`、`待查航次（4）`、`多个期初`、`成环`、`缺档`、`实测存量不一致`、`现用账不闭合`、`改号保存`；`GET /api/handover` 返回 `counted=7 grand=1900 segments=[950,650,120,180]`；
   - 网页表单把登记 #2 期末号 `HO-200→HO-777`：段立即变为 `[1,2]=650 / [3]=300 / [4,5]=650 / …`；改回 `HO-200` 后恢复 `[950,650,120,180]`、合计 1900；
   - 100 字符超长号经网页提交：出现“保存失败，沿用原登记和汇总”，API 复查号码仍是 `HO-200`；
   - API 建核查→登记→`POST /cases/<id>/delete`（302）→`/api/handover` 该登记 `missing=true, status=missing`，名称快照仍在；
   - 极端：删掉全部 13 个示例核查后 `/handover` 仍 200，13 笔全缺档、0 段，重号/成环仍按保留号码判出 4 个待查；
   - 回归：首页、`/cases/1` 200 且有“登记到单船交接账”；再载内置 sample，API 仍 `closed=true total=1,780 conclusion=exceeds`；gunicorn 错误日志无意外 traceback（仅测试中故意触发并被捕获的保存异常日志）。
3. **原有核查走查结论保持有效**：最少换班第 3 班 / 1630 L、核实后第 1、4 班、旧方案 `usability.usable=false`、15 班 400、不闭合示例拦截、GB18030 上传等（由 25 个原有用例与此前 curl 记录保证，本次未改动这些路径的行为）。
4. **性能**：14 班满配全枚举平均约 **0.20 s/次**（本机）；交接账核对是登记数的线性 + 建图遍历，示例 13 笔与常规页面均为毫秒级。
5. `docker-compose.yml` 已用 PyYAML 解析校验（services/web、端口 8000+5000→8000、命名卷、healthcheck 均在）；Dockerfile `COPY app` 会自动带上新增的 `handover.py`/`handover_demo.py`/`templates/handover.html`，启动命令与已实测的 gunicorn 方式一致。

---

## 九、未完成项 / 限制（如实说明）

1. **本交付沙箱内没有 docker / docker-compose / dockerd / podman，也没有 `/var/run/docker.sock`**（本次再次确认 `command -v docker/podman/docker-compose` 均为空），因此 **仍未能在本机实际执行 `docker compose up --build`**。已完成的替代验证是：PyYAML 解析 compose 通过、Dockerfile 命令与已实测的 gunicorn 启动方式一致、全部依赖在 Python 3.11 虚拟环境安装且 45 个测试通过、并用同一 gunicorn 入口做了真实 HTTP 走查。首次在有 Docker 的环境构建时建议人工跑一次 `docker compose up --build`，打开 <http://localhost:8000/handover> 点示例按钮即可。
2. 环境中没有无头浏览器，未做截图像素级视觉核对；已用 `html.parser` 校验标签闭合，并通过 Flask 测试客户端断言与真实 HTTP 抓取的关键文案/徽章/金额 grep 验证。
3. **交接账目前是单本“单船”账**，没有多船/船名维度与切换；题意“先按全部登记核对交接号”即对这本账的全部 `handover_entries` 生效。若将来要同时管理多艘船，需要加 `ship_id` 并把重号/成环核对范围限定到同一艘船。
4. 重号核对采用题目“**涉及航次**都列为待查”的较严口径：某号有多个期初（或期末）时，连该号另一端唯一的期末（或期初）持有航次也一并待查——因为它交接的正是这张争议单号。若审计口径只想标记重复角色的持有方，可在 `app/handover.py` 第 1 步收窄。
5. 按任务范围未做登录鉴权、多租户与 CSRF 防护；SECRET_KEY 在 compose 中给了默认值，正式内网部署请通过环境变量覆盖，并置于反向代理/鉴权之后。
6. CSV 没有官方固定 schema，解析器按题目语义做了常见中英文/长表/位置兜底；若审计方实际模板表头非常特殊，可能需要在 `app/core.py` 的别名表中增补列名。
7. 搜索为精确暴力枚举（14 班内瞬时完成）；若将来放宽班数上限，需要改为带约束的动态规划/搜索算法。
8. 核实“撤销”会保留 `verifications` 行并写 `revoked_at`，页面只展示当前有效核实状态；暂无独立的审计时间线页面（数据已留存，可直接查库）。
