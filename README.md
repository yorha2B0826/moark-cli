# moark-cli（模力方舟命令行工具）

[![CI](https://github.com/yorha2B0826/moark-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/yorha2B0826/moark-cli/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](pyproject.toml)

> **非官方社区项目**：本项目由社区维护，与模力方舟（MoArk）、Gitee AI / 开源中国官方无关，也未获得官方背书。接口以[官方文档](https://moark.com/docs/openapi/v1)为准，可能随时变化。

在终端里使用[模力方舟](https://moark.com)（MoArk / Gitee AI）的 Serverless API：对话、生成图片/视频、语音合成/识别、向量化、重排、查询余额，管理异步任务，以及算力市场的算力容器实例（创建/启停/SSH/端口/销毁）。

只用 Python 标准库，无第三方依赖；兼容 OpenAI 风格的 `https://api.moark.com/v1` 接口。

> 官方 `gai` 命令行工具用于上传模型/数据集；本工具聚焦 **API 调用与算力容器** 场景，提供类 colab-cli 的「开机 → 执行 → 自动关机」工作流。

## 安装

需要 Python ≥ 3.9 与 [uv](https://docs.astral.sh/uv/)（也可以用 pipx）。

```bash
# 直接从 GitHub 安装
uv tool install git+https://github.com/yorha2B0826/moark-cli.git
moark --version

# 或克隆后本地安装（参与开发推荐 editable）
git clone https://github.com/yorha2B0826/moark-cli.git
cd moark-cli
uv tool install --editable .
```

> `uv tool install` 会把 `moark` 放进 `~/.local/bin`（确保在 PATH 中）。卸载用 `uv tool uninstall moark-cli`。

## 快速开始

1. 在 <https://moark.com/dashboard/tokens> 创建访问令牌。
2. 保存令牌（会调用余额接口验证）：

```bash
moark login <你的访问令牌>
```

3. 挑选模型并对话：

```bash
moark models --type chat --limit 10
moark chat -m kimi-k3.2-flash "用三句话解释量子纠缠"
```

## 命令一览

| 命令 | 作用 |
| --- | --- |
| `moark login [TOKEN]` / `moark logout` | 保存 / 删除访问令牌（配置文件权限 600） |
| `moark config show\|set\|unset\|path` | 查看/修改配置（api-key、base-url、model、system-prompt、reasoning-effort） |
| `moark models [QUERY]` | 模型列表（`--type chat/image/video/audio/tts/asr/embed/rerank/...`、`--vendor`、`--long`、`--json`） |
| `moark capabilities` | 查看文本模型支持的推理强度档位 |
| `moark chat` | 流式对话；支持系统提示、图片输入、多轮交互、`--json` |
| `moark image` | 文生图，自动下载保存（URL 或 Base64） |
| `moark image-edit` | 图片编辑（`-i` 原图、`--mask` 掩膜） |
| `moark video` | 文生视频 / 图生视频：提交任务 → 轮询 → 下载（`--no-wait` 只提交） |
| `moark task list\|status\|show\|wait\|result\|cancel\|quota` | 异步任务管理 |
| `moark compute specs\|stock\|images\|list\|show\|ssh\|save-passwd\|passwd\|exec\|connect\|upload\|download\|create\|start\|stop\|reboot\|delete\|jupyter\|ports` | 算力市场：实时库存、算力容器实例的创建与管理、SSH 执行与自动关机 |
| `moark tts` | 文本转语音（默认保存 mp3/wav 等音频文件） |
| `moark asr` | 音频转文字（multipart 上传） |
| `moark embed` | 文本向量化（输出 OpenAI 兼容 JSON） |
| `moark rerank` | 查询-文档重排，表格或 JSON 输出 |
| `moark balance` | 查询资源包总额 / 已用 / 余额 |
| `moark api METHOD PATH` | 透传任意接口（CLI 未封装的接口或调试） |

所有命令都支持 `--help`。通用选项 `--api-key`、`--base-url`、`--timeout`（HTTP 超时秒数，须大于 0）、`--no-color` 既可放在具体子命令之后（`moark models --no-color`），也可放在最前面（`moark --no-color models`）。

## 常用示例

### 对话

```bash
# 单轮流式（内容写到 stdout，思考过程默认只在终端里以灰色写到 stderr）
moark chat -m DeepSeek-V4.1-Flash-1214 "写一个快速排序"

# 系统提示 + 参数 + 模型特有字段（-P 的值按 JSON 解析）
moark chat -m kimi-k3.2-flash -s "你是资深运维" --temperature 0.3 \
  --max-tokens 1024 --reasoning-effort high -P top_k=20 "排查磁盘满"

# 多模态图片输入
moark chat -m Qwen3-VL --image ./screenshot.png "这个报错怎么修？"

# 管道输入
git diff | moark chat -m DeepSeek-V4.1-Flash-1214 "总结这次改动"

# 多轮交互模式
moark chat -m kimi-k3.2-flash -i
#   /help /clear /model [名称] /system [文本] /exit

# 脚本里使用 JSON
moark chat -m kimi-k3.2-flash --json "hi" | jq -r '.choices[0].message.content'
```

默认模型可写入配置：`moark config set model kimi-k3.2-flash`。
`--json` 会强制非流式并输出完整响应。`-P` 附加字段不会覆盖 `model`、`stream`、`messages` 等核心字段；交互模式不接受 `--json`、`--no-stream`、`--image`。

### 图片

```bash
moark image -m flux-3-image-klein "赛博朋克风格的橘猫" -o cat.png
moark image -m Kolors "水墨江南" --size 1024x1024 --count 4 -o ./out/   # 生成 out/moark-image-<时间>-1.png ...
moark image -m flux-3-image-klein "cat" --json                         # 打印原始 JSON，不下载

moark image-edit -m Kolors -i cat.png "改成水彩风格" -o watercolor.png
moark image-edit -m dreamo -i face.png --mask mask.png "换背景" -o out.png
# -i 与 --mask 也支持直接传图片 URL
```

* `-o` 省略时在当前目录生成 `moark-image-<YYYYMMDD-HHMMSS>.<ext>`（同名时自动追加 `-1`、`-2`…）。
* `-o` 给目录（或以 `/` 结尾）时在该目录内生成文件名；`-n > 1` 且给的是文件名时生成 `name-1.png`、`name-2.png`…
* 输出的本地路径为绝对路径，方便脚本赋值。`tts` / `asr` 的 `-o` 遵循同样的目录语义。
* `embed` / `rerank` 的 `-m` 必填；`chat` 的 `-m` 可省略（读取配置 `model` 或 `$MOARK_MODEL`）。

### 视频与异步任务

```bash
# 提交并等待（默认每 5 秒轮询，最长 30 分钟），完成后自动下载
moark video -m <视频模型> "一只猫在太空漫步" -o cat.mp4
moark video -m <视频模型> --image first.png "镜头缓慢拉远" -o out.mp4

# 只提交，立即返回 task_id
moark video -m <视频模型> "ship" --no-wait
moark task wait <task_id> -o out.mp4 --wait-timeout 3600

moark task list --page 1 --size 20
moark task status <task_id>
moark task show <task_id>
moark task result <task_id> -o out.mp4
moark task cancel <task_id>
moark task quota
```

任务状态：`waiting` / `in_progress` / `success` / `failure` / `cancelled`。
结果下载链接有效期约 24 小时，请及时用 `task result` / `task wait` 保存到本地。
`--wait-timeout` 会同时限制每次状态请求的超时，避免单个慢请求把总等待时间拖长。`--json` 与 `-o` 不能同时使用，且在提交/请求前就会校验。

### 算力容器（算力市场）

`moark compute` 调用算力市场开放 API（`/compute/*`），与网页控制台使用同一个访问令牌：

```bash
moark compute specs                                    # 查看专区/型号/显存/价格（目录，不含库存；--zone 过滤）
moark compute stock                                    # 查看算力市场实时库存（可租/总数）；--available / --nodes / --model / --json
moark compute images --zone gitee --spec-id 7          # 查看该型号可用镜像
moark compute create --zone gitee --spec-id 7 --image pytorch-2.5-cu12 \
  --gpu-num 1 --gpu-vram 80                            # 创建实例（下单租用，会产生费用）
moark compute create ... --wait                        # 创建并等待进入 running，打印 SSH 命令
moark compute list                                     # 查看实例（--ids / --json）
moark compute show <实例ID>                            # 完整 JSON（含 ssh_props）
moark compute passwd <实例ID>                          # 设置 SSH 密码并保存本机凭据；加 --reboot 自动重启生效（≥12 位且含大写字母）
moark compute save-passwd <实例ID>                     # 仅把已有 SSH 密码保存到本机（不调用接口）
moark compute ssh <实例ID>                             # 打印 ssh 连接命令（从 ssh_props 解析）
moark compute exec <实例ID> -- nvidia-smi              # SSH 执行命令（远端退出码即本命令退出码）
moark compute exec <实例ID> --start --stop -- python train.py  # 关机则自动开机，跑完（含失败/Ctrl-C）自动关机
moark compute connect <实例ID> --stop                  # 交互式 SSH，退出后自动关机
moark compute upload <实例ID> ./code.py /root/         # scp 上传（目录自动 -r）
moark compute download <实例ID> /data/out.txt ./       # scp 下载
moark compute jupyter <实例ID>                         # 获取 Jupyter Token
moark compute ports add <实例ID> 8080 8000             # 添加公网 HTTP 端口映射（1024-29999）
moark compute ports rm <实例ID> 8080                   # 删除端口映射

moark compute start <实例ID>                           # 有卡开机
moark compute start <实例ID> --no-gpu                  # 无卡开机（低费率）
moark compute stop <实例ID>                            # 关机（按量实例暂停计费，数据保留 36 小时）
moark compute reboot <实例ID>                          # 重启
moark compute delete <实例ID> -y                       # 销毁（不可恢复、清除全部数据；非交互必须 -y）
```

**类似 colab-cli 的"用完就停"用法**：

```bash
# 设置一次密码并保存到本机凭据（0600）；--reboot 会自动重启实例让新密码生效
moark compute passwd <实例ID> --reboot
# 一条命令完成：开机 -> 执行 -> 关机（--stop 在命令成功/失败/Ctrl-C 时都会尝试关机）
moark compute exec <实例ID> --start --stop -- python train.py
# 也可以只针对已停止实例做无卡开机（低费率）
moark compute exec <实例ID> --start --no-gpu --stop -- bash -lc 'ls /data'
# 交互式登录，退出后自动关机
moark compute connect <实例ID> --stop
```

说明：

* `--stop` 会在命令结束后调用关机接口停止计费（即使实例原本就在运行也会关）；如果自动关机失败，会打印警告并返回非零退出码，请立即手动 `moark compute stop <实例ID>`。
* SSH/scp 使用系统 OpenSSH 客户端；密码从本机凭据（`~/.config/moark/ssh_credentials.json`，0600）读取，也可用环境变量 `MOARK_SSH_PASSWORD` 覆盖。密码通过 `SSH_ASKPASS` 传给 ssh/scp，不会出现在命令行参数里；首次连接会 `accept-new` 接受主机指纹。
* 远端命令只有一个参数时按 shell 命令串原样执行（可含 `;`、`|`、`&&` 等，如 `-- 'echo a; uname -a'`）；多个参数按 shell 引用规则拼接（如 `-- sh -c 'echo hi there'`）；带选项的命令请放在 `--` 之后：`moark compute exec <实例ID> -- ls -la`。
* 只有 `running` 状态的实例能 SSH；`exec/connect --start` 会在 `stopped` 时自动开机（默认有卡，`--no-gpu` 为无卡低费率），并等待进入 `running`（`--interval` / `--wait-timeout` 可调）。

注意：

* `compute specs` 是型号价目表，不代表当前有库存；下单前先看 `compute stock`（数据来自算力市场网页接口，非官方 OpenAPI，库存实时变化）。同一型号可能有多个显存档位/虚拟 GPU 版本（如曦云 C550 的 16/32/64 GB），创建时请同时传 `--zone`、`--spec-id` 和 `--gpu-vram`。
* 按量计费为后付费，但**创建时会预冻结 1 小时费用**，余额（含代金券/算力券）不足将无法创建；余额耗尽时实例会被立即自动销毁并清空数据。无卡开机费率为 GPU 数量 × 0.5 元/小时。
* 创建与开机（有卡/无卡）会产生费用；关机期间按量实例暂停计费，超过 36 小时未开机将自动销毁。
* 数据请放在 `/data` 或 `/root`（更换镜像时保留）；销毁会清除全部目录，不可恢复。
* 首次 SSH 连接前需设置密码（`moark compute passwd --reboot`）：至少 12 位、至少一个大写字母、仅限数字/大小写字母/英文标点。
* 实测（2026-12-28 真实实例）：`change-pass` 修改的 SSH 密码需要重启实例后才生效，`passwd --reboot` 会改密并自动重启、等待 `running`；另外创建时传入的 SSH 密码在首次启动可登录，但关机再开机后可能失效，执行过一次 `passwd --reboot` 后新密码在后续关机/开机中持续有效。
* 公网端口映射目前只支持 HTTP 协议，容器端口范围 1024-29999；需避开 SSH 与 Jupyter 端口。
* 实例状态：`pending` / `running` / `stopped` / `restarting` / `failed`。

### 语音

```bash
moark tts -m F5-TTS "你好，欢迎使用模力方舟" -o hello.mp3
moark tts -m <模型> "hello" -P voice=<音色> -P response_format=wav -o hi.wav
moark tts -m <模型> "文本" -o - > out.mp3           # 二进制直接写 stdout
moark tts -m F5-TTS "文本" -o ./out/               # 目录内生成 moark-tts-<时间>.mp3

moark asr -m SenseVoiceSmall ./audio.mp3
moark asr -m SenseVoiceSmall ./audio.wav --language zh --json
moark asr -m SenseVoiceSmall ./audio.mp3 -o transcript.txt
moark asr -m SenseVoiceSmall ./audio.mp3 -o ./out/     # 生成 moark-asr-<时间>.txt
moark asr -m SenseVoiceSmall https://example.com/a.mp3  # 直接传音频 URL
```

### 向量、重排、余额

```bash
moark embed -m bge-m3 "你好世界"
moark embed -m bge-m3 "文本一" "文本二" --dimensions 512
moark embed -m bge-m3 --file lines.txt
cat lines.txt | moark embed -m bge-m3

moark rerank -m bge-reranker-v2-m3 "什么是量子纠缠" "文档1" "文档2" "文档3"
cat docs.txt | moark rerank -m bge-reranker-v2-m3 "query" --top-n 3
moark rerank -m bge-reranker-v2-m3 "query" "a" "b" --json

moark balance
moark balance --json
```

`embed` 默认输出 API 原始 JSON（`--json` 等价）。

### 透传任意接口

```bash
moark api GET /tasks -q page=1 -q size=10
moark api GET /models -q include_details=false --no-auth
moark api POST /messages -d '{"model":"...","max_tokens":256,"messages":[{"role":"user","content":"hi"}]}'
moark api POST /translate -d @body.json
moark api GET /tokens/packages/balance --raw | jq .
```

* `-d` 支持内联 JSON、`@文件`、`-`（stdin）。
* `-H 'Name: Value'`、`-q KEY=VALUE` 可重复；`--raw` 不格式化响应。
* 3xx/4xx/5xx 会以 `moark: 错误: HTTP <code>: <message>` 写到 stderr 并返回退出码 1。

## 配置

配置文件：`~/.config/moark/config.json`（目录 700，文件 600；`MOARK_CONFIG_DIR` 可覆盖目录）。

```bash
moark config show                  # 令牌脱敏显示，并标出来源（环境变量/配置文件）
moark config set model kimi-k3.2-flash
moark config set reasoning-effort high
moark config set base-url https://api.moark.com/v1
moark config unset model
moark config path
```

优先级（从高到低）：

| 配置 | 环境变量 | 配置文件键 | 命令行参数 |
| --- | --- | --- | --- |
| 访问令牌 | `MOARK_API_KEY`（兼容 `GITEE_AI_API_KEY`） | `api_key` | `--api-key` |
| 基础地址 | `MOARK_BASE_URL` | `base_url` | `--base-url` |
| 默认模型（仅 chat） | `MOARK_MODEL` | `model` | `-m/--model` |
| 系统提示词（chat） | — | `system_prompt` | `-s/--system`、`--system-file` |
| 推理强度（chat） | — | `reasoning_effort` | `--reasoning-effort` |

默认基础地址是 `https://api.moark.com/v1`。访问令牌只会发送给 API 主机本身，跨主机重定向或下载结果文件（第三方存储/预签名 URL）时都会移除 `Authorization`，不会附带令牌。

## 退出码与输出约定

* `0` 成功；`1` API 或运行期错误（stderr 打印 `moark: ...`，无堆栈）；`2` 命令行用法错误（argparse）；`130` Ctrl-C。
* 网络中断、超时、非 2xx、非法 URL/请求头、写入文件失败等都会转成一行可读错误，不打印 Python 堆栈。
* 机器可读输出（`--json`、`embed`）写 stdout；进度、思考过程、用量写 stderr。
* `--json` 与 `-o` 不能同时使用（`--json` 不下载文件）。`video --no-wait` 时 stdout 只打印 task_id。
* 颜色仅在终端（TTY）启用，遵循 `NO_COLOR`。

## 项目状态与已知限制

- 版本 0.1.x（beta）；62 个基于本地 mock 服务的单元测试。
- 已在真实账号上验证：`models`、`compute specs/stock/images/list/show/ssh`、`create`（CPU 实例）、`exec`、`upload`、`download`、`stop`、`start`、`reboot`、`delete`、`passwd --reboot`，以及 `exec --start --stop` 自动开关机流程。
- 仅通过单元测试 / mock 验证（尚未做完整真实端到端验证）：对话/图片/视频/语音/向量等 Serverless 命令、`compute ports`、`compute jupyter`、`connect` 交互式会话、GPU 有卡开机。
- `compute stock` 的数据来自算力市场网页接口（`https://moark.com/api/base/market/products`），不在官方 OpenAPI 内，属于 best-effort，可能随官方改动失效；其余命令基于官方 OpenAPI（<https://moark.com/v1/yaml>）。
- 实测平台行为：`change-pass` 修改的 SSH 密码需要重启实例后生效（用 `moark compute passwd --reboot` 一步完成）；创建时传入的 SSH 密码在实例首次启动可登录，但关机再开机后可能失效，执行过一次 `passwd --reboot` 后新密码可持续使用。关机 36 小时后实例自动销毁，按量计费创建时会预冻结 1 小时费用。
- 本项目不处理充值与账户资金；所有计费相关操作（创建、开机）都会直接调用官方接口。

## 开发与测试

```bash
git clone https://github.com/yorha2B0826/moark-cli.git
cd moark-cli
python3 -m unittest discover -s tests -v     # 本地 mock HTTP 服务，62 个用例
PYTHONPATH=src python3 -m moark_cli --help
```

代码结构：

```
src/moark_cli/
  cli.py           参数树与入口
  client.py        HTTP / SSE / multipart / 下载 / 错误解析（纯标准库）
  config.py        配置与环境变量
  context.py       公共选项、客户端构造
  files.py         从输出中提取 URL/Base64 并保存
  tasks.py         异步任务轮询
  ui.py            颜色、表格、扩展名嗅探、JSON 打印
  util.py          参数/输入/输出路径工具
  commands/        account / models / chat / image / video / audio / vector / tasks / compute / api
tests/test_cli.py  子进程级端到端测试（mock 服务端）
```

接口定义来自官方 OpenAPI：<https://moark.com/docs/openapi/v1>（`https://moark.com/v1/yaml`）。

## 许可证

[Apache License 2.0](LICENSE) © 2026 async
