---
version: alpha
name: "闲鱼智能监控台"
description: "面向中文开发者与选品操作者的高密度、证据优先本地监控控制台。"
colors:
  background: "hsl(210 40% 98%)"
  foreground: "hsl(222.2 84% 4.9%)"
  surface: "hsl(0 0% 100%)"
  primary: "hsl(217.2 91.2% 59.8%)"
  success: "hsl(142.1 76.2% 36.3%)"
  warning: "hsl(37.7 92.1% 50.2%)"
  danger: "hsl(0 84.2% 60.2%)"
  border: "hsl(214.3 31.8% 91.4%)"
  muted: "hsl(215.4 16.3% 46.9%)"
  focus: "hsl(217.2 91.2% 59.8%)"
typography:
  sans:
    fontFamily: "ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif"
  mono:
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
rounded:
  DEFAULT: "0.75rem"
  sm: "0.375rem"
  md: "0.5rem"
  lg: "0.75rem"
  xl: "1rem"
omitted:
  - section: spacing
    reason: "Tailwind spacing utilities are the established runtime owner; this feature does not change the scale."
components:
  button:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.surface}"
    rounded: "{rounded.md}"
    height: "2.5rem"
  card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.xl}"
  dialog:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.lg}"
  toast:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.lg}"
---

# 闲鱼智能监控台 Design System

## Overview

### Creative North Star

界面像一张持续更新的“商品观察台账”：商品图和价格是主证据，推荐、选品、跟踪状态像贴在证据旁的清晰标记。它不是营销商城，也不是炫技的数据大屏。

### Product context and register

- **Audience and primary job:** 中文开发者与选品操作者需要快速搜索、审核、跟踪商品，并区分原始记录、推荐判断和运行状态。
- **Target market and evidence:** 当前业务围绕中国闲鱼平台，依据仓库 README、中文文案和现有结果/选品流程。
- **Locale and language policy:** `zh-CN` 为主要界面，`en-US` 保持功能等价；业务术语不混用“删除”“暂停”“隐藏”。
- **Usage scene:** 桌面端高频操作为主，窄屏可完整完成关键动作；信息密度高，但每张卡片只保留一个明确的下一步动作。
- **Register:** 产品型控制台。
- **Memorable signature:** 商品卡片上的证据状态层——推荐、选品和持续跟踪各自独立，不用一个徽标冒充另一种事实。
- **Restraint:** 数据修改、确认和失败恢复遵循熟悉的按钮、对话框与 toast，不新增装饰性动效。
- **Anti-references:** 不做电商促销页式强刺激 CTA，不做霓虹监控大屏，不用颜色单独表达状态。
- **Token ownership/runtime mapping:** 本文件记录现有视觉意图；运行时颜色和半径仍由 `web-ui/src/assets/main.css`、Tailwind 与共享 UI 组件负责。新增功能必须复用共享组件，不复制 token。

## Colors

蓝色 `primary` 表达安全的主操作和键盘焦点；绿色只表示已确认成功或正在跟踪；琥珀色表示可恢复的暂停或需关注状态；红色只用于失败和不可逆删除。白色半透明表面、低对比边框和浅灰背景维持现有台账层次。状态必须同时有文字或图标。

## Typography

系统无衬线字体负责中文正文与控件，Microsoft YaHei 作为 Windows 中文回退。价格和运行数字使用等宽数字特性或 mono 字体。正文保持正常大小写；英文全大写只用于现有的短数据标签，不用于主要操作。

## Layout

结果页延续响应式商品卡片网格：手机一列、平板两列、桌面三到四列。异步按钮在空闲、处理中和失败时保持相同高度与宽度。卡片图片固定 `4:3`，正文自然增高；不为一个状态增加全页固定高度或新的滚动容器。

## Elevation & Depth

静态层次优先使用色调和边框；商品卡片沿用现有轻玻璃阴影，悬停只做克制的阴影和图片缩放。对话框是唯一高层覆盖面，toast 使用共享固定区域。暗色模式沿用运行时 token，不单独硬编码浅色语义。

## Shapes

共享控件默认 12px 左右圆角，卡片和主要表面使用 16px，状态徽标可用胶囊形。危险动作不通过更夸张的形状吸引点击，而通过明确文案和语义色区分。

## Components

### Foundational visual states

每个动作覆盖默认、悬停、可见焦点、按下、禁用、忙碌、成功和错误。加载内容保留原有几何；后台刷新不清空可读商品。失败保留当前结果和用户选择，并提供原位重试。

### Buttons and actions

每张结果卡片只显示一个持续跟踪主动作：`持续跟踪`、`跟踪中`、`恢复跟踪` 或忙碌文案。暂停属于可恢复操作，使用应用内确认；删除结果继续使用危险语义，并与暂停完全分离。按钮复用共享 `Button`，忙碌时禁用并设置 `aria-busy`。

### Navigation and data display

结果卡片保留商品详情链接、选品状态与跟踪状态的独立展示。页面刷新后所有跟踪状态从服务端批量读回，不使用浏览器内存冒充持久化事实。

### Forms and overlays

确认使用共享 Reka UI Dialog，包含标题、后果说明、取消和真实动作动词。Toast 只确认结果；需要重试的错误同时留在卡片附近。当前功能不新增表单控件或浏览器原生确认框。

### Iconography

继续使用 Lucide 线性图标，尺寸 12–16px，关键动作始终保留文字标签；图标不单独承担“暂停”“跟踪”含义。

### Motion

只使用现有颜色、阴影和轻微旋转过渡表达状态，遵守 `prefers-reduced-motion`。不增加循环装饰动画；忙碌旋转图标只在请求进行期间出现。

### Content and data visualization

文案从操作者视角说明结果：`已加入持续跟踪`、`已暂停，历史记录保留`。不把选品业务状态称为本地采集状态，不把暂停称为删除，不展示原始后端异常。

## Do's and Don'ts

- **Do:** 将原始结果、选品状态、本地跟踪状态分别呈现并从各自权威源读回。
- **Do:** 在忙碌、失败、刷新和窄屏状态下保持主动作位置稳定。
- **Don't:** 用“跟踪中”同时表示自研选品状态和本地调度状态。
- **Don't:** 因暂停或删除结果而清除观测历史。
