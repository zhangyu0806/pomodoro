# 番茄钟 Pomodoro

一个用[个人设计语言系统](https://github.com/zhangyu0806/design-language)搭建的极简番茄钟。专注 / 短休 / 长休三模式，可调时长，明暗双主题，全程纯语义化设计变量。

也是 design-language 系统的一个**实战示例**：展示如何复制 starter、喂 AI 设计规范、配中文字体，做出一个完整可用的真实应用。

## 功能

- 专注（25min）/ 短休（5min）/ 长休（15min）三模式切换
- 开始 / 暂停 / 继续 / 重置
- 标签页标题同步倒计时，页面和标题都会提示暂停与结束，无需通知权限
- 专注完成后可一键开始短休，每累计完成 4 轮建议长休。休息结束后可一键开始专注
- 三种模式可各自设置 1–60 分钟，支持一键恢复默认时长
- 今日完成的专注轮数、分钟数和累计轮数
- 刷新或重新打开时恢复计时进度、模式、时长和轮数
- 明暗主题一键切换
- warm preset：霞鹜文楷（中文）+ Satoshi（英文）

## 技术栈

Vite 6 · React 19 · TypeScript · Tailwind CSS v4

## 快速开始

```bash
# 1. 配齐字体（首次必跑，字体不进仓库——见下方「字体」）
./scripts/setup-fonts.sh

# 2. 跑项目
bun install
bun run dev      # 开发
bun run build    # 构建（含 tsc 类型检查）
bun run preview  # 预览构建产物
```

> 没跑第 1 步也能起，但中英文字体会回退到系统默认，看不到真实设计效果。

## 计时回归测试

计时尚未开始时，调整时长会立即更新倒计时。计时中、暂停或结束后，调整或恢复默认时长会在下轮生效，当前进度和轮数保留。需要立即使用新时长时，点「重置」。

切到后台再回来时，根据本轮的截止时间更新倒计时。暂停时保留不足一秒的余量，点「继续」从原进度计时。重复点选当前模式会保留进度，切换到其他模式会放弃未完成的计时。只有专注倒计时归零才计入轮数。

今日统计按浏览器本地日期计算。跨午夜的专注整轮计入截止日，分钟数以本轮时长为准。休息、暂停时间和未完成的专注不计入。只保留最近一个有完成记录的日期汇总和累计轮数，旧版没有日期的轮数仅计入累计。

到时后停在结束状态，等你选择下一步。点「开始短休」「开始长休」或「开始专注」按设置时长直接计时，点「重来」则重复刚结束的模式。也可以自行切换模式。

倒计时数字可供读屏软件查询，状态提示仅在模式或计时状态变化时更新，避免每秒播报。浏览器冻结后台页面时，标题可能延迟更新，恢复后会重新核对进度。

同一浏览器中打开相同站点的多个标签页会共用一只番茄钟。关闭页面后，运行中的专注若已到期，下次打开会补记一轮，暂停的计时则保持原有余量。状态只存储在本机浏览器中。浏览器禁用本地存储时仍可正常计时，刷新后恢复默认值。

构建后可用 Python Playwright 在 Chromium 中模拟时间。测试直接加载本地 `dist/`，无需启动开发服务器。

```bash
bun run build
python -m pip install "playwright>=1.45"
python -m playwright install chromium
python tests/test_timer.py -v
```

## 字体

字体二进制**不进仓库**（体积大，且 Satoshi 等有再分发授权限制）。`scripts/setup-fonts.sh` 自动从官方源下载英文字体，并对中文字体按 `src/` 里实际用到的字做 subset（每个中文字体压到几十 KB）。

中文 subset 需要 `fonttools`：

```bash
python3 -m venv .venv && .venv/bin/pip install fonttools brotli
```

**改了中文文案后要重跑 `setup-fonts.sh`**，否则新增的字会因不在 subset 里而回退到系统字体（表现为同一行字号 / 字形不一致）。

## 设计语言

- `.ai/DESIGN.md` — 全局设计 DNA 与 NEVERS（喂给 AI）
- `.ai/presets/warm.md` — 当前 preset 规范
- `CLAUDE.md` — AI 生成 UI 前必读的硬性约束

所有颜色 / 圆角 / 过渡都走语义变量（`var(--color-*)` 等），禁用 Tailwind 默认色，build 时会校验。改 UI 前先读 `CLAUDE.md`。

完整设计系统、四套 preset、字体工具链见上游仓库：
https://github.com/zhangyu0806/design-language

## License

MIT
