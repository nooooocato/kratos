# Kratos Feedback 使用说明书与风险披露

> **一句话定位**：多台电脑同时干活时，不用再从分机导出工单、手动复制整理——喊一句 `/kratos-feedback`，Agent 离线取证 + 机检脱敏，你扫 10 秒点个头，直接提成一条带环境指纹的 GitHub Issue，回主机集中拉单修 Kratos。

---

## 一、为什么长出这个功能

一台电脑开太多项目会 OOM，分流到两三台机子并行跑之后，最折磨的不是写代码，而是**在分机踩到 Kratos 的协议坑，反馈根本流转不回主机**：导出工单、切聊天软件传文本、回主机再一条条人工归档，折腾两次就懒得记了，同一个坑下次照踩。

所以把 `/kratos-feedback` 扩成了**「零依赖纯 Python 脚本 + 3 级自动降级 + 两步人眼确认」**的闭环：
- **跨平台通用**：只靠 Kratos 本身就需要的系统 Python（纯 stdlib，兼容 `python -B -S`），Windows / macOS / Linux 和任意 AI 宿主全通；
- **方便省心**：配一张只管单仓写 Issue 的小 Token 文件，多台机共用；啥都不配也能直接吐预填链接；
- **轻型不重**：零第三方包、零常驻 MCP/后台进程，顺手把防泄密检查从“求模型自觉”变成了确定性代码拦截。

---

## 二、30 秒上手配置（三档任选，按优先级自动降级）

### 档位 1（推荐，跨机最省心）：单仓 Fine-grained PAT 文件
1. 浏览器直达 GitHub 新建细粒度 Token 页面：  
   https://github.com/settings/personal-access-tokens/new
2. 页面里只改 4 处：
   - **Token name**：随便起，比如 `kratos-feedback`；
   - **Expiration**：选你顺手的周期（到期换一张覆盖文件即可）；
   - **Repository access**：选 **Only select repositories** → 仅勾 **`nooooocato/kratos`**（或你自己的目标仓）；
   - **Permissions → Repository permissions → Issues**：选 **Read and write**（`Metadata` 会自动变成 Read-only，其余全部保持 `No access`）。
3. 点最底部的 **Generate token** 复制 `github_pat_...`（**绝对不要贴进任何 AI 聊天窗口**），在每台需要的电脑上放进 `~/.config/kratos/feedback_token`：

**Windows（PowerShell 7）**：
```powershell
New-Item -ItemType Directory -Force "$HOME\.config\kratos" | Out-Null
Set-Content -Path "$HOME\.config\kratos\feedback_token" -Value '<粘贴github_pat_到这里>' -Encoding utf8NoBOM
```

**macOS / Linux**：
```bash
mkdir -p ~/.config/kratos
printf '%s\n' '<粘贴github_pat_到这里>' > ~/.config/kratos/feedback_token
chmod 600 ~/.config/kratos/feedback_token
```

*(也支持用环境变量 `KRATOS_FEEDBACK_TOKEN` 覆盖；多台电脑可以共用同一张单仓最小权限 Token。)*

### 档位 2（顺手复用）：本机已登录的 `gh` CLI
如果这台机本来就装了 GitHub CLI 并登录过 `github.com`，啥都不用配，脚本会自动离线探测并复用 `gh issue create`（强锁 `github.com`，不会误发到企业内网 GHE）。

### 档位 3（零配置兜底）：预填 GitHub Web 链接
新机器既没放 Token 也没装 `gh` 也没关系：`--check` 过关后直接吐出一条预填好 `title / body / labels` 的 `https://github.com/<owner>/<repo>/issues/new?...` 链接，浏览器点开直接点 Submit，照样不用手抄（超 6000 字符自动安全截断并提示）。

---

## 三、日常怎么用（两步确认闭环）

1. **在任意项目卡壳时，直接喊 `/kratos-feedback`**（可以顺嘴补一句哪步卡住了，不补也行，Agent 不会反问挤牙膏）。
2. **Step 1（冷取证 + 离线机检 + 亮草稿并硬停）**：
   - 满足条件时优先派独立只读冷子代理取证，避免热会话自审甩锅；
   - 主会话调 `scripts/submit_feedback.py --check` 跑离线隐私扫雷（不发任何网络请求），命中残留业务词/路径/分支/slug 直接打回自愈；
   - 过检后在聊天窗里**一步亮出一屏草稿 + 自动环境指纹**并停下：
     - 如果你本来只要草稿 → 到这里直接收工；
     - 如果本机无凭据（`web_url`）→ 直接一并附上预填提交链接收工，不浪费来回确认；
     - 如果本机有 PAT 或 `gh` → 等你花 **10 秒扫完草稿确认无敏感信息**，回一句「发」。
3. **Step 2（另轮确认后一键提单）**：
   - 收到你明确确认后，Agent 带着同一份过检正文与 Step 1 生成的 8 位 `confirm_hash` 调 `--submit`，脚本二次复扫并核验哈希一致后提单，把真实 Issue 链接贴回来（自动带 `[feedback][<anchor>]` 标题与 `feedback` 标签）。
4. **回主机集中消费**：
   - 回主机打开 Kratos 仓，拉一遍 `open` 且带 `feedback` 标签的 Issue，即可按锚点和环境指纹批量复盘改规则。

---

## 四、多机溯源与配置速查

每条过检草稿都会自动附带 1 行极简环境指纹（会在 Step 1 直接展给你扫读，绝不暗中塞进正文）：

```text
- 环境指纹：`kratos 1.6.0@535d9ef | Windows 11 / py3.13 / pwsh | node:Miao-Desktop | conv:d8142149 | ext:agy-fast`
```

- **`kratos 1.6.0@535d9ef`**：一眼分清分机是不是忘了 `git pull` 停在老版本。
- **`node:Miao-Desktop`**：默认取本机系统短主机名，方便多机一眼认人；需要改代号或匿名化见下表。
- **`conv:d8142149`**：会话 UUID 前 8 位（非 UUID 自动转单向 8 位哈希）。回对应机器找 `~/.gemini/antigravity/brain/d8142149*` 就能 1 秒定位原始 `transcript.jsonl`。
- **`ext:agy-fast`**：仅写死探测与 `kratos_hook.py` 存在耦合的 `agy-fast`；**不扫描、不输出任何其他插件或自定义 Skill**。

### 常用覆盖项（均为可选）

| 需求 | 配置文件或环境变量 | 说明 |
| :--- | :--- | :--- |
| 改发私有反馈仓 | `KRATOS_FEEDBACK_REPO="owner/private-repo"` | 覆盖默认的 `nooooocato/kratos`（或 CLI 传 `--repo`） |
| 给某台机改安全别名 | 写 1 行代号到 `~/.config/kratos/feedback_node`（或 `KRATOS_FEEDBACK_NODE`） | 覆盖默认短主机名，例如 `worker-02`（1–24 位 ASCII） |
| 某台机强制匿名机号 | 往 `~/.config/kratos/feedback_node` 写 `anon`（或 `--node anon`） | 输出 6 位匿名哈希 `node:h:<6-hex>` |
| 关闭自动环境指纹 | CLI 传 `--no-env` | 完全不附 `- 环境指纹：` 行 |
| 验证本机配置（零外网） | `"测试正文" \| python -B -S <plugin_dir>/scripts/submit_feedback.py --check --title "test" --body-file -` | 看到 `channel=token_file` 即凭据就绪 |

---

## 五、风险披露与安全边界（严肃部分，请上线前通读）

> [!CAUTION]
> 以下风险均为真实工程边界，不存在“绝对自动安全”。只要开启自动外发，以下每一条都必须由使用者知情并承担对应操作纪律。

### 1. 公开仓库外发具有不可逆性
默认目标仓 `nooooocato/kratos` 为公开仓库。Issue 一旦 POST 成功，即便几秒内手动删除，GitHub 通知邮件、Webhook、订阅客户端或第三方索引仍可能已捕获原文。
- **GitHub 不会替你脱敏业务词、项目名或私有架构细节**（Secret Scanning 仅针对少数标准密钥格式）。
- **缓解措施**：如在强保密/涉密项目中使用，务必将 `KRATOS_FEEDBACK_REPO` 指向公司内部私有仓，或完全不配置凭据、只把脱敏草稿复制走内部流转。

### 2. 确定性隐私机检存在固有盲区（绝不可替代 10 秒人眼审查）
`scripts/_kratos/feedback_privacy.py` 只能机械拦截可结构化识别的特征：当前 `--workspace` 的仓名/remote/全部分支与 Tag/Kratos 轨与知识卡 slug/真实存在的相对业务文件路径、OS 用户名与主机名（正文内）、绝对与环境变量路径、IPv4/IPv6、邮箱、非目标仓 URI、常见密钥前缀与当前活动 Token。

以下内容**机检无法可靠拦截**：
- 自然语言描述中手写的**业务专有名词、客户代号、产品名、未入 git 元数据的内部模块简称**；
- 不含路径、IP 或已知密钥格式的**业务源码片段或带业务语义的报错原文**；
- 在本仓提反馈时顺带提及的**其他业务仓库名称**（动态采集仅扫描 `--workspace` 所在单仓）。

**结论**：机检只是防低级手滑的第一道铁轨；Step 1 的 **10 秒人眼通读是不可省去的最后防线**。

### 3. 默认短主机名（`node:<hostname>`）可能暴露公司资产或个人身份
为兼顾多台个人电脑开箱溯源，`node:` 默认输出本机短主机名（如 `Miao-Desktop`），并在 `- 环境指纹：` 这一行专门放行该主机名本身的 `OS_USER` 拦截（正文其他行出现仍会拦截）。
- **风险**：如果该机是公司配发电脑，主机名常包含公司缩写、员工姓名、部门代号或资产编号（如 `ACME-ZHANGSAN-LT09`），直接放行即构成明确信息泄露。
- **缓解措施**：在公司机或任何不愿公开机器名的设备上，务必在首次使用前写入 `~/.config/kratos/feedback_node`（填中性代号如 `box-02`，或直接填 `anon` 切换为不可逆 6 位哈希 `node:h:<6-hex>`），并在 Step 1 核对首行指纹。

### 4. 明文 Token 文件的本机权限与越权风险
`~/.config/kratos/feedback_token` 以纯文本保存在用户目录下。脚本层面已禁用 HTTP 3xx 重定向、硬锁目标 API 为 `https://api.github.com`、禁回显脱敏、且限制读取大小，但无法阻挡**同一系统账户下运行的其他恶意进程或不受信任的构建脚本**直接读取该文件。
- **铁律**：严禁放入拥有全账号 `repo` 写权限的 Classic PAT 或宽作用域 Token；**只能放单仓且仅勾选 `Issues: Read and write` 的 Fine-grained PAT**（即使泄露，攻击面也被物理锁死在单个反馈仓的 Issue 读写，动不了你任何代码仓）。
- **运维习惯**：macOS / Linux 保持 `chmod 600`；设备弃用、外借或怀疑被恶意依赖扫盘时，立刻在 GitHub 后台吊销（Revoke）该 Token；**永远不要把 Token 内容粘贴进 AI 对话框**。

### 5. 两步确认门禁在自动化宿主下的信任边界
`--confirm-hash` 机械锁死了「`--check` 过检文本与 `--submit` 提交文本字节级一致」，并阻断未过机检直接外发；同时 `SKILL.md` 明确写死「首轮预授权无效，须审阅最新草稿后另轮明确回复确认」。
- **边界**：本地 CLI 本身无法在密码学意义上验证“屏幕前确有真人审阅并拍板”。如果你在完全无人值守模式运行 Agent，且宿主配置了**全自动放行所有 Shell 命令执行（YOLO / Auto-approve）**，异常模型理论上仍可能在单轮内连续调 `--check` 再调 `--submit`。
- **缓解措施**：在无人值守或全自动放行 Shell 的环境中，**不要配置 `feedback_token` 或已登录 `gh`**——移除凭据后，工具在物理上退化为纯只读预填链接模式，零自动外发能力。

### 6. 元数据关联风险（`node` / `conv` / `ext`）
`conv` 仅保留随机 UUID 前 8 位（非 UUID 强制单向哈希），本身不包含业务内容；`ext` 仅探测 `agy-fast`。但在公开仓长期积累多条反馈后，外部观察者仍可从 `node`、时间戳与 `kratos` 版本推测出同一节点的工作节奏、操作系统与工具链偏好。如介意此类元数据关联，调用时加 `--no-env` 或使用私有目标仓。
