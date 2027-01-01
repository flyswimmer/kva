# kva — 知识视频独立 Agent

把 `~/.claude/skills/knowledge-video-agent`（火山方舟知识视频 skill）封装成**可独立运行的交互式 Agent**：
给它一个主题（如"守株待兔"），它自动搜集材料、推荐风格、起草制作要求，经你确认后提交云端制作，
实时监控进展、代拟回复云端提问，最后下载成片并做 ffprobe/抽帧验收。

```
kva new "守株待兔" --audience 小学生            # 全自动跑到"等待确认"检查点
kva new "光合作用" --style 扁平MG插画 --materials ./生物课本.pdf
kva resume                                     # 续跑最近一次作业（跨退出/跨机器重启均可）
kva status                                     # 非交互查看进展
```

## 需求

- Python 3.10+（源码/pip 安装方式需要；**二进制安装不需要 Python**）
- Windows / Linux / macOS 均支持
- `ffmpeg` / `ffprobe` 在 PATH 中（下载验收与图/视频素材校验用）
  - Windows: `winget install Gyan.FFmpeg` · macOS: `brew install ffmpeg` · Linux: `apt install ffmpeg`
- 环境变量 `ARK_API_KEY`（火山方舟国内北京区，需已开通知识视频场景）
- 无需安装 Claude 或 skill：skill 客户端与提示词模板已内置（`kva/_vendor/`）。
  开发机若存在 `~/.claude/skills/knowledge-video-agent` 则优先使用本机版本，
  `KVA_SKILL_ROOT` 可显式指定。

## 安装

### 方式一：可执行文件（推荐，免 Python 环境）

从 [Releases](../../releases) 下载对应平台文件，放入 PATH 即可：

| 平台 | 文件 | 安装 |
|---|---|---|
| Linux x86_64 | `kva-linux-x86_64` | `chmod +x` 后移到 `/usr/local/bin/kva` |
| Windows x86_64 | `kva-windows-x86_64.exe` | 重命名为 `kva.exe`，放入 PATH 目录 |
| macOS Apple Silicon | `kva-macos-arm64` | `chmod +x`；首次运行前 `xattr -d com.apple.quarantine kva-macos-arm64` |

> Intel Mac 无预构建二进制（GitHub 已退役 Intel macOS runner），用下方源码安装方式，任何架构均可。

### 方式二：源码 / pip 安装

```bash
uv venv && uv pip install -e .        # 或 pip install -e .（需较新 setuptools）
kva self-test                          # 离线自测（skill 客户端自测 + 本地模块，不调云端）
```

### 自行构建可执行文件

PyInstaller **不能交叉编译**，需在目标平台上构建（CI 已自动化，见下）：

```bash
python3 scripts/sync_vendor.py         # 刷新内置 skill 客户端副本（发布前必跑）
pip install -e ".[build]"
pyinstaller kva.spec                   # 产物 dist/kva（Windows 为 dist\kva.exe）
./dist/kva self-test                   # 验证二进制
```

推送 `vX.Y.Z` tag 到 GitHub 会自动触发 `.github/workflows/release.yml`：
三目标（linux-x86_64 / windows-x86_64 / macos-arm64）矩阵构建、
二进制冒烟测试、附加到 Release。

## 交互

进入 REPL 后管线自动推进：**收集材料 → 拟制作要求 → ⏸等待确认 → 提交制作 → 监控进展
→ （云端提问 ⏸等待回复）→ ⏸成片候选 → 下载验收**。⏸ 为检查点，其余阶段自动执行。

| 键 / 命令 | 作用 |
|---|---|
| `Esc` | 中止当前步骤（阶段状态保留；云端会话不受影响） |
| `Ctrl+C` ×2 | 退出程序（状态落盘，`kva resume` 续跑） |
| `/status` | 作业面板：阶段、风格、会话、素材、输出 |
| `/events [N]` | 事件时间线（本地动作 + 云端消息合流） |
| `/search <词>` | 补充搜索材料并重新提炼事实 |
| `/add <路径>` | 登记本地素材（pdf/png/jpg/mp4/mov/avi，提交时经 Files API 上传） |
| `/facts` `/draft [意见]` | 查看材料要点 / 查看或按意见修改制作要求草稿 |
| `/style [名｜custom 描述]` | 9 种内置风格（火柴人/日漫/儿童绘本卡通/水墨国风/水彩/像素/3D卡通/扁平MG/实拍）+ 自定义；未指定时 LLM 按主题受众推荐 |
| `/confirm` | 确认草稿 → 创建会话并提交制作 |
| `/question` `/reply [文本]` | 查看云端提问与草拟回复 / 发送回复（一律经用户确认） |
| `/watch` `/collect` | 继续监控 / 下载成片并验收 |
| `/revise <要求>` | 原会话提交修改要求，产出 v2/v3（保留旧版） |
| `/model` `/help` `/quit` | 查看 LLM / 帮助 / 退出 |
| 自由文本 | 与 agent 大脑对话（问进展、讨论素材与风格） |

LLM 默认自动从 ARK 账号可用模型中选择（DeepSeek 优先，排除 seedance/seedream 等非对话模型），
`KVA_MODEL` 或 `--model` 可覆盖；`kva models` 列出可用模型。

## 架构

```
tui.py        prompt_toolkit REPL + rich 面板；Esc/Ctrl+C 键绑定；管线跑在工作线程
pipeline.py   阶段状态机（确定性骨架），LLM 只在阶段内做内容工作，不做自由 ReAct
brain.py      ARK OpenAI 兼容 chat（纯标准库）：提炼/荐风格/起草/判断云端消息/挑成片
search.py     Bing 抓取为主、ddgs/DDG-HTML 兜底的多引擎搜索 + 网页正文提取
styles.py     风格预设库（name/aliases/description/guidance 四要素）
skill.py      importlib 加载 skill 客户端并复用其全部云端安全语义
events.py     append-only JSONL 事件日志（进展的事实源）
job.py        最小状态投影 job.json（原子写，resume 用）
```

- **状态目录**（默认 Windows `%LOCALAPPDATA%\kva`、macOS `~/Library/Application Support/kva`、
  Linux `$XDG_DATA_HOME` 或 `~/.local/share/kva`，`KVA_HOME` 可覆盖）：0700 目录 + 0600 文件，
  含 job.json、events.jsonl、skill 客户端的 attempt/receipt、output/ 成片与抽帧。
- **安全语义沿用 skill**：写前 attempt、成功 receipt、相同 ID 改输入拒绝、POST 结果未知不自动重投、
  签名 URL 脱敏不落日志、旁白稿类回复标注 NEEDS_USER 必须用户定夺。
- **退出即 detach**：本地退出不影响云端制作；`kva resume` 接回监控。

## 测试

```bash
python3 tests/test_offline.py    # 全流程 mock 测试（管线各阶段/取消/续跑/超时/失败）
kva self-test                    # skill 客户端离线自测 + 本地模块
```

## 边界

- 风格/时长/分辨率是**制作目标**，云端服务不保证精确还原。
- HTTP 200 仅表示受理；`idle` 不等于成片成功；验收以 ffprobe + 完整解码 + 抽帧人工核对为准。
- 素材仅支持 PDF/PNG/JPEG/MP4/MOV/AVI（客户端校验）；Word/PPT 先导出 PDF，三维工程先渲染。
