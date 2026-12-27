# 托盘界面字号与字重规范

托盘 UI（`apps/tray/ui/`）的所有字号、行高与字重变量只在 [theme.css](../../apps/tray/ui/theme.css) 一处定义与维护，本文只约定角色分工与防回归规则，不重复抄写具体数值。

## 角色层级

所有页面按文字角色归级，同类文字跨页面保持同一级，不再用 0.5px 差异凑层次：

- **辅助（`--text-xs`）**：次要说明、时间、标签、徽标、表头与辅助提示；界面文字不低于此级。
- **正文（`--text-sm`）**：列表主项、按钮、输入框、下拉框、设置项标签、常规说明与终端正文。
- **小标题（`--text-md`）**：分区标题、卡片标题、列表主卡片名与顶栏品牌名。
- **页标题（`--text-lg`）**：页面主标题、弹窗标题以及紧凑区域内的二级大数字（如环形图中心与项目分项统计）。
- **大数字（`--text-metric`）**：用量总览 KPI、订阅剩余额度与选位统计等大号数字。
- **唯一例外（`--text-micro`）**：仅限图表坐标刻度、峰值角标与纯数字序号/单位角标；禁止用于普通说明、标签或正文文字。

## 配套规则

- **等宽字体**：代码、路径、版本号、时间戳等使用 `var(--mono)`，字号沿用同角色 `--text-*` 变量，不另设一套字号表。
- **字重与灰度**：层次由灰度（`--ink` / `--soft` / `--muted` / `--faint`）和三档字重（`--fw-regular` / `--fw-medium` / `--fw-semibold`）拉开，不再使用中间字重或超粗字重。
- **行高与控件尺寸**：调整字号时同步选用 `--lh-tight` / `--lh-snug` / `--lh-normal` / `--lh-relaxed` 并校对按钮、徽标、输入框、图表留白和表格列宽，避免挤压、截断或撑出边框。
- **办公室画布**：环绕画布上的字随镜头缩放，写成 `calc(N * var(--tu))` 这样的形式，单位只用 `--u`、`--tu`、`--su`、`--au`，N 只取 `--text-xs` 至 `--text-metric` 的数值（现用 12、13、15）；放大时可再用 `--k` 封顶。画布上的字重和其他页面一样用 `--fw-*`。这种写法只限 `chat.css` 与 `office-look.css`。
- **蜂巢图数字**：按格子大小在 `--text-md`、`--text-sm`、`--text-xs`、`--text-micro` 中取一档，不按比例算出中间字号。
- **视觉隐藏例外**：窄窗下隐藏顶栏文字而保留无障碍名称允许使用 `font-size: 0`；常规元素禁止写数字字号或数字字重（包括 `font:` 简写与 JS 内联样式/配置，终端等 JS 控件从 `getComputedStyle(document.documentElement)` 读取 `theme.css` 变量）。

## 自动检查

回归检查见 [typography-tokens.test.cjs](../../apps/tray/ui/tests/typography-tokens.test.cjs)，随 `node --test apps/tray/ui/tests/*.test.cjs` 自动运行，覆盖 `apps/tray/ui/` 下除 `theme.css` 外的全部 CSS 和全部 JS，没有豁免文件。
