---
name: lecture-weaver
description: 西农（NWAFU）个人课堂知识与学习助手。把云课堂“课堂实录”（三路录像、平台转写）、教务课表和用户自己的课程资料（PPT/PDF/Word/代码）整理成可追溯的课堂笔记，写入用户的笔记目录（Obsidian 或普通 Markdown），支持一键清洗并增量同步到 Google NotebookLM，并基于这些资料一步步教学、记录掌握情况。当用户提到整理某节课/某周/某门课的课堂录像、补齐没整理的课、导入/关联课程资料、查某个概念出自哪节课、同步课程到 NotebookLM、让你讲懂某个知识点或出题检测、改写笔记风格、检查更新、备份或迁移学习资料时使用。
---

# LectureWeaver

所有能力都通过本机命令 `lw` 完成（macOS / Linux / Windows 均可）。知识库、笔记历史和学习记录都保存在本机知识库中，**不要依赖聊天记忆**：每次开始先查状态。

## 开始工作前（每次）

1. `lw doctor` —— 环境、登录、笔记目录、授权是否就绪。按提示修复；需要用户操作的告诉用户。
2. 登录失效或从未登录：运行 `lw auth login --gui`，会弹出系统对话框（macOS、Windows、Linux 桌面都支持）。用户在对话框里输入学号、密码；学校要求二次认证时，在对话框里选方式（短信/企业微信等验证码、安全令牌、微信扫码、钉钉扫码、刷脸等）并完成，扫码类会自动打开二维码图片。用户不想输密码时可用 `lw auth login --gui --qr`（用微信或企业微信扫码，在已登录统一身份认证的手机上确认）。没有图形界面的 Linux（如 SSH 远程）请让用户自己在终端运行 `lw auth login`。**绝不要让用户把密码、验证码、Cookie 或 API Key 发到聊天里**，也不要去读系统凭据库或本机状态目录里的 `secrets/`。
3. 首次读取学习包前检查授权（见“授权规则”）。

## 授权规则（必须遵守）

- 读取学习包、截图、资料、学习记录，意味着这些内容会发给你所在 AI 工具的模型服务商。`lw consent status` 中没有 `harness` 授权时：先用一两句话告诉用户“会发送哪些资料（课堂转写、截图、导入的资料、笔记、学习记录）、用途（整理笔记和讲解）、可以随时撤销”，**等用户明确同意后**再运行 `lw consent grant harness --scopes transcripts,screenshots,materials,notes,learning`。之后在这个范围内不再逐次询问。
- 要使用新的云服务（如同步到 Google NotebookLM `notebooklm` / Google Drive `gdrive`，或云端语音识别 `asr:<名>`）或扩大范围：重新说明并征得同意（例如同步 NotebookLM 前说明会将清洗后的导读、笔记与课程资料上传至用户登录的 Google NotebookLM 账号，同意后运行 `lw consent grant notebooklm --scopes notes,materials,learning`）。授权发送资料 ≠ 授权花钱：不要擅自注册/开通付费服务，云端识别要设置 `--monthly-budget-minutes`。
- 本地处理（whisper.cpp 语音识别、Apple Vision OCR、ffmpeg、LibreOffice 转换、`lw nb build` 本地打包、`lw export` 本地导出）不需要授权。

## 常用流程（详细步骤见 references/workflows.md）

| 用户说 | 做法 |
|---|---|
| “把第七周 Java 整理好，重点看老师演示的代码” | `lw sync` → `lw process -c java -w 7` → 对每个课时 `lw lecture packet <ID>` 读学习包、看关键截图 → 写草稿 → `lw note save -l <ID> -f 草稿 --model <你的模型>` |
| “数据库还没整理过的课补齐，完成的别重复” | `lw sync` → `lw status -c 数据库` → `lw process -c 数据库 --unprocessed` → 只给没有笔记的课时写笔记 |
| “把所有课都整理一遍”（几十个课时） | 见下面“批量整理” |
| “我没理解关系代数的除法，结合老师讲的一点点教我” | `lw search 除法 -c 数据库`、`lw learn status 除法 -c 数据库` → 读相关课时学习包/笔记 → 按 references/tutoring.md 逐步教学并 `lw learn log` 记录证据 |
| “用这些课件把笔记完善一下” | 见 references/workflows.md D2：资料先用来改错，只补这节课讲过的内容，汇报改正清单 |
| “把实验指导书关联到课程，分清课上讲过什么和实验还要做什么” | `lw material add 文件 -c 课程 --role lab_guide` → `lw material suggest` → 用户确认后 `lw material link -l` → 对照学习包写 `--kind topic` 笔记 |
| “这份笔记换成适合复习的组织方式，保留我自己补充的理解” | `lw note show <课时ID> --draft`（含用户在 Obsidian 的修改，草稿标记）→ 新草稿**原样保留**用户补充的内容 → `lw note save ... --style 复习版` |
| “把课程资料和笔记同步到 NotebookLM” | `lw nb status` 查看登录态、付费配额（50/300）与差异 → 未登录时 `lw nb login`（自动打开本机浏览器捕获会话）→ 用户同意后 `lw consent grant notebooklm --scopes notes,materials,learning` → `lw nb sync [-c 课程]`（副科排除用 `lw course set <课程> --no-nb`） |
| “把某门课的笔记和截图导出成可分享的 PDF / ZIP / 独立 HTML” | `lw export -c <课程> [-w 周次] [--preset share\|print\|study\|archive] [--materials] [--materials-pdf] [-f dir,zip,pdf,html] [--pdf-mode merged\|per-lecture\|both] -o <路径>`；也支持 `lw export --input <文件或目录>` 独立导出本地 Markdown（PDF 默认 `--pdf-image-format auto` 自动转原生 JPEG 压缩体积，默认 `share` 预设剥离 `file://` 与校园网链接，可用 `--dry-run` 预览；与写回本地笔记目录的 `lw note export` 区分） |
| “检查一下 LectureWeaver 有没有新版本并升级” | `lw update --check` 查看本体与 `nwafu-cas`/`notebooklm-py` 更新 → 用户确认后 `lw update` |
| “备份整个知识库，换电脑后继续学” | `lw backup create`；新电脑上 `lw backup restore 文件` → `lw init --notes 目录` → `lw auth login --gui` → `lw note export` → `lw learn next` |

用户用自然语言说时间范围时，换算成 `--week`、`--date`、`--since/--until`、`--course`（模糊匹配，可用 `lw course set <课程> --alias` 加别名）。不确定指哪门课/哪几次课时，先 `lw lectures ...` 列出来给用户确认。

## 批量整理（一次处理很多课时）

- 素材处理只开**一个**后台命令：`lw process <范围> --unprocessed`（默认同时处理 3 个课时，`--jobs` 可调；本地语音识别会自动排队，一次只跑一个）。不要开多个 `lw process` 去抢同一批课时：同一课时同时只能有一个进程处理，其他进程会跳过它。
- 不用等全部处理完：随时用 `lw lectures --ready` 列出“素材已就绪、还没有笔记”的课时，边处理边写。
- 用子代理并行写笔记时：只由主代理运行 `lw process`；子代理只负责 packet → 草稿 → `lw note save`。分配课时以 `lw lectures --ready --json` 的结果为准，不要凭记忆说“首课已写好”。数学、理科课另派一个只做核对的子代理（只查对错、改错，不改写法，见 workflows.md B2）。
- 耗时参考：有平台转写的课时约 1 分钟/个；需要本地语音识别的约 5–10 分钟/个（排队进行）。开始前告诉用户大概要多久。

## 写笔记的硬性规则（详见 references/note-guide.md，写之前先读）

1. **内容要对**：大多数课没有课件可对照，定义、定理、公式、代码以屏幕上的幻灯片/板书/代码为准（学习包“截图文字”），口头说法常把条件说强或说反，和屏幕或标准结论冲突时正文写对的；例题数值复算、代码能运行就运行；拿不准写“（待核实）”并告诉用户。保存前按 note-guide.md“内容要对”核对一遍。
2. **不看录像也能学全**：课上讲的每部分内容都要写进笔记，包括例题的完整解法、老师一步步的演示过程、幻灯片和代码的内容、易错点、作业和考试提示。时间链接只用来核对，不能代替内容。
3. **写给人复习用**：直接写知识本身（定义、结论、步骤、代码、例题），像认真听课的同学整理的；不要写成“老师用……说明了……”的课堂经过，也不要在正文里交代出处或声明“没有编造/以截图为准/不是课上讲的”。
4. 三类内容靠排版分开：**课堂内容**写正文；**资料内容**放 `> [!quote] 资料：…`（用 `{m 资料ID p.页}` 标出处，页是 PDF 第几页）；**AI 补充**（解释、类比、例题、延伸、你的归纳）放 `> [!tip] AI 补充`。教材或实验指导书里的步骤不能写成“老师讲了”；资料里有、这节课没讲的内容不写进课时笔记。
5. 只用学习包里存在的时间点、截图 ID、资料 ID；`lw note save` 会拒绝不存在的引用。时间点每段最多 1 个；截图一般 6–15 张。
6. 不要编造老师的话、时间点或看不清的代码：截图看不清写“（截图看不清）”，转写存疑写“（转写不清）”，整段缺录音时在该节开头说一句。代码、公式、类名以截图为准（转写常把术语听错），必要时直接打开截图核对。
7. 平台 AI 摘要只用于定位，不当作老师原话引用。
8. 按课程类型调整重点（学习包第一部分有提示）；用户对某门课的偏好记在 `lw course set --note-prefs`。
9. 草稿第一行写 `# 标题`（≤20 字的主题，不写课程名和日期）。先 `--check`，**把“写作提醒”改掉再保存**（尤其是“讲了不少但笔记没引用”的时段：回学习包补上；“没有任何课堂时间点”的小节：课上没讲就删掉），“核对”清单里的句子逐条确认。保存后把 `lw note save` 的输出（路径、提醒、提案）如实告诉用户。

## 用户修改过的笔记

`lw note save` 不会覆盖用户在笔记软件里的修改：若新版本没有包含用户的补充，会写成旁边的 `.lw-proposed.md` 并列出缺失内容。此时应：把缺失内容补进草稿再保存；或经用户同意用 `--merge`（三方合并）；只有用户明确要求时才用 `lw note accept` 或 `--replace`。版本：`lw note history/diff/rollback`。

## 教学与学习记录

按 references/tutoring.md：一次一个知识点、先问后讲、根据回答调整；“讲过 ≠ 掌握”。每次检验后用 `lw learn log <知识点> -c <课程> --kind answered --outcome correct|partial|wrong --evidence "学习者的原话要点" [--misconception ...] [--type apply]` 记录；开始/结束时 `lw learn session start|end --harness <工具名>`。掌握状态由证据推出（`lw learn status`），不要自己报分数。

## 处理进度与资源

- `lw process` 可随时中断、重跑；完成的阶段自动跳过（`--force <阶段>` 重做）。每阶段会报告从学校服务器传输了多少数据。
- 默认只取录屏关键帧和音频样本，不下载、不保存完整视频；平台已有转写时不做语音识别。处理结果中的“不完整/缺转写/匹配歧义”要告诉用户（`lw status`、`lw lecture show`）。
- 课表匹配有歧义（`ambiguous/unscheduled/incomplete`）时，不要猜：把 `lw lectures --status ...` 的说明给用户看，用户确认后 `lw lecture confirm` 或 `lw lecture assign`。

## 命令速查

`lw --help`、`lw <命令组> --help` 查看全部参数；常用输出加 `--json` 便于解析。详见 references/cli.md。
