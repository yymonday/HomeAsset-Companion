---
name: HomeAsset Companion
description: 柔和底色、分类色、圆角、轻阴影，沿用原设计。
colors:
  category-digital: "#4A90E2"
  category-appliance: "#D35400"
  category-transport: "#50E3C2"
  category-service: "#9013FE"
  category-memorial: "#E91E63"
  category-other: "#C4A484"
  summary-history: "#7E57C2"
  summary-current: "#E53935"
  benefit-gold: "#FFD700"
  benefit-orange: "#FFA500"
  card-surface: "var(--card-background-color, #FCFBF9)"
  detail-inner-surface: "var(--card-background-color, #ffffff)"
  summary-inner-surface: "var(--card-background-color,#fff)"
  detail-text: "var(--primary-text-color,#383b40)"
  summary-text: "var(--primary-text-color, #333)"
  detail-secondary: "var(--secondary-text-color,#656668)"
  compact-secondary: "var(--secondary-text-color,#737373)"
  recessed-surface: "var(--secondary-background-color, #EAE6DF)"
  compact-warning: "var(--error-color,#b3261e)"
  dialog-focus: "var(--primary-color,#9013FE)"
  on-category: "white"
  quiet-action: "rgba(128,128,128,.05)"
typography:
  detail-days:
    fontFamily: "var(--ha-font-family,'Helvetica Neue',Arial,sans-serif)"
    fontSize: "3.8rem"
    fontWeight: 800
    lineHeight: 1
    letterSpacing: "-1px"
  detail-title:
    fontFamily: "var(--ha-font-family,'Helvetica Neue',Arial,sans-serif)"
    fontSize: "1.3rem"
    fontWeight: 700
    lineHeight: 1.35
  detail-stat:
    fontSize: "1.15rem"
    fontWeight: 800
  detail-label:
    fontSize: "0.75rem"
    fontWeight: 500
  detail-tag:
    fontSize: "0.76rem"
    fontWeight: 600
  summary-title:
    fontSize: "1.27rem"
    fontWeight: 740
  summary-value:
    fontSize: "clamp(1.17rem,3.6cqi,1.42rem)"
    fontWeight: 780
    letterSpacing: "-.35px"
  compact-title:
    fontFamily: "var(--ha-font-family,'Helvetica Neue',Arial,sans-serif)"
    fontSize: "15px"
    fontWeight: 700
    lineHeight: 1.4
  compact-value:
    fontSize: "17px"
    fontWeight: 750
    lineHeight: 1.3
  compact-label:
    fontSize: "12px"
    lineHeight: 1.4
  dialog-title:
    fontFamily: "var(--ha-font-family,Arial,sans-serif)"
    fontSize: "16px"
    fontWeight: 600
    lineHeight: 1.4
rounded:
  full-card: "24px"
  compact-card: "20px"
  tile: "16px"
  detail-panel: "14px"
  icon: "12px"
  control: "8px"
spacing:
  gap-4: "4px"
  gap-8: "8px"
  gap-12: "12px"
  gap-14: "14px"
  inset-16: "16px"
  summary-gap: "18px"
  full-inset: "24px"
components:
  detail-card:
    backgroundColor: "{colors.card-surface}"
    textColor: "{colors.detail-text}"
    rounded: "{rounded.full-card}"
    padding: "{spacing.full-inset}"
  summary-card:
    backgroundColor: "{colors.card-surface}"
    textColor: "{colors.summary-text}"
    rounded: "{rounded.full-card}"
    padding: "clamp(14px,4cqi,24px)"
  compact-card:
    backgroundColor: "{colors.card-surface}"
    textColor: "{colors.detail-text}"
    rounded: "{rounded.compact-card}"
    padding: "{spacing.inset-16}"
  detail-dialog:
    backgroundColor: "{colors.card-surface}"
    textColor: "{colors.detail-text}"
    rounded: "{rounded.full-card}"
    padding: "0"
    width: "min(580px,calc(100vw - 32px))"
  payment-primary:
    backgroundColor: "var(--dc-theme)"
    textColor: "{colors.on-category}"
    rounded: "{rounded.control}"
    padding: "10px 14px"
  payment-secondary:
    backgroundColor: "{colors.quiet-action}"
    textColor: "{colors.detail-text}"
    rounded: "{rounded.control}"
    padding: "10px 14px"
  payment-input:
    backgroundColor: "{colors.recessed-surface}"
    textColor: "{colors.detail-text}"
    rounded: "{rounded.control}"
    padding: "10px 12px"
  soft-tag:
    backgroundColor: "{colors.recessed-surface}"
    textColor: "{colors.detail-text}"
    typography: "{typography.detail-tag}"
    rounded: "{rounded.control}"
    padding: "5px 10px"
---

# Design System: HomeAsset Companion

## Overview

**Creative North Star: "柔和底色、分类色、圆角、轻阴影，沿用原设计"**

这是既有 Home Assistant 卡片的现状记录与已批准的局部扩展，不是视觉身份变更。以上描述沿用用户确认的品牌语言；前置信息只索引源码已使用的值，不引入运行时变量、字体或配色。

详情卡保留完整信息层级，汇总卡保留统计结构；新增小卡提供概览并进入原详情弹窗。方向依据 [PRODUCT.md](PRODUCT.md) 与 [交互契约](docs/UI_INTERACTIONS.md)，源码位置和审查限制见 [证据记录](docs/UI_DESIGN_EVIDENCE.md)。

**Key Characteristics:**

- 主题表面与文字随 HA，分类色负责识别。
- 原详情、汇总与小卡保留各自密度、圆角和轻阴影。
- 概览进入完整详情，关闭回到原小卡。

## Colors

### Primary

分类是并列语义，没有另设全局品牌主色。`category-digital` 对应数码、`category-appliance` 对应家电、`category-transport` 对应出行、`category-service` 对应虚拟服务、`category-memorial` 对应珍藏与纪念事件，`category-other` 为其他类别及后备。详情用 `--dc-theme`，小卡用 `--dc-small-theme`；详情的 `--dc-theme-rgb` 由同一分类色计算。

### Secondary

汇总卡金额使用主题主文字色，顶部色条和图标标明分类。历史成本用 `summary-history`、当前运行用 `summary-current`、净投入沿用数码分类色；权益保留 `benefit-gold` 到 `benefit-orange` 的既有渐变。小卡异常使用 `compact-warning`，不替换分类色含义。

### Neutral

`card-surface`、两种内层表面、主次文字与凹槽底色均保留 HA 变量引用和组件后备值。详情与汇总的主文字后备不同；小卡次文字后备也不同。它们不是本集成拥有的全局明暗主题值；预览页的主题配色不进入规范。

## Typography

详情卡优先使用 HA 字体，未设置时沿用 `detail-days` 和 `detail-title` 的后备字体；统计值、标签分别沿用 `detail-stat`、`detail-label`、`detail-tag`。这些是既有卡片的兼容记录，不是要求新页面选用该字体。

汇总卡继承所在 HA 环境的字体，标题与数值见 `summary-title`、`summary-value`。小卡字体使用 `compact-title` 的 HA 引用；指标沿用 `compact-value` 并启用等宽数字（`font-variant-numeric: tabular-nums`），标签使用 `compact-label`，底部摘要为同字号、行高（1.5）。弹窗标题独立使用 `dialog-title`。保留原 rem 与新局部 px 的实际差异，不合成统一比例字阶。

## Layout

卡片按照所在 HA 栏目的可用宽度调整布局，预览和生产共用同一份 CSS。

| 组件 | 宽度规则 |
| --- | --- |
| 原版汇总 | 400px 以下一列，400px 起两列，924px 起四列。投入明细独立成行，580px 起分两列 |
| 窄版汇总 | 指标始终逐行排列。长金额可以单独占一行并靠右对齐。投入明细与统计说明默认折叠 |
| 详情卡 | 340px 以下金额单列，常规两列。620px 起且有六项时分三列。480px 以下配件单列，付款输入字号 16px |
| 独立小卡 | 270px 及以下两项指标逐行横排。220px 及以下状态放在名称下方，名称最多两行 |
| 查找资产 | 两种汇总卡右上角提供搜索入口，点分类后在标题下展开明细。搜索框独占一行。分类、状态、排序在 520px 以上并排，356 至 520px 分类独占一行，355px 及以下全部分行。440px 及以下只保留放大镜或关闭图标，金额排在名称与状态下方。输入字号 16px，按钮高度至少 44px。关闭详情后回到原记录，收起面板后回到入口 |
| 资产待办 | 两种汇总卡共用折叠面板，空列表隐藏。460px 及以下首项预览另起一行，列表状态排到名称下方。筛选和行按钮最小高度 44px。关闭详情后焦点返回对应行，行消失时返回待办标题或卡片标题 |
| 恢复任务 | 两种汇总卡共用。状态条和各项数量同时显示，筛选与前后任务按钮可换行。仅在管理员展开预检并有任务时显示进度 |

弹窗默认宽度见 `detail-dialog.width`，最大高度（`calc(100dvh - 32px)`），内部滚动、标题栏固定在顶部。**仅详情弹窗的视口 ≤480px** 时，宽度与最大高度各减去（16px），外壳使用 `compact-card` 圆角，正文水平内距（8px）；不改变内部原详情卡的圆角。所有上述阈值均属对应组件，不构成全局屏幕规则。

## 记录设置

使用 HA 自带的菜单、选项、日期和分组表单。新增时先显示记录类型。已有项目排在添加和返回之前，最多五项时平铺，超过五项时收进下拉列表。项目操作页先列常用修改，再列返回，最后放删除。基础信息优先于可折叠的外观区。危险操作明确展示对象和影响，并要求单独确认。

## Elevation & Depth

柔和表面叠加轻阴影；数值模块与输入区有局部内凹层次。详情、汇总与小卡的阴影各有原值，不能为了统一而互换。完整阴影值收于 sidecar 的 `extensions.shadows`：`detail-card`、`summary-card`、`compact-card`、`detail-dialog` 分别对应外层；`detail-panel` 与 `summary-tile` 对应内层。弹窗遮罩保留（`rgba(0,0,0,.4)`），只在详情弹窗出现。

## Shapes

详情与汇总外壳使用 `full-card`，小卡使用 `compact-card`；这两个半径是有意保留的继承差异。内层统计与配件使用 `detail-panel` 或 `tile`，图标容器使用 `icon`，局部字段、软标签与付款按钮使用 `control`。详情分类角标保留原非对称圆角（`24px 0 16px 0`），不据此统一其他容器。

## Components

- **详情与汇总：** 保留完整大卡、分类角标、大数字和既有统计层级。生产图标使用现有 `ha-icon` / MDI；用户图片保留原显示方式，没有新增装饰位图。
- **独立小卡：** 名称、图标、状态、两项指标和至多一条摘要；长名称省略但保留完整可访问名称。缺失或不可用数值显示破折号及原因，未找到主传感器时禁用入口。悬停使用既有局部浅灰（`rgba(128,128,128,.035)`），焦点为分类色描边（2px，内偏移 −3px）；仅在允许动效时过渡背景色（0.15s ease）。
- **详情弹窗：** 复用 `device-companion-card` 实例；关闭按钮、Escape 或点击外侧关闭，焦点返回原小卡。保留滚动锁和保存期间的关闭提示；弹窗从所属小卡同步 HA 主题变量与 `color-scheme`。
- **详情内付款控件：** 主操作使用分类色，次操作使用柔和灰底，字段使用原凹槽底色；焦点描边为分类色（2px，外偏移 3px）。付款区按钮最小高度（44px），字体与间距不外推给其他表单。
- **软标签：** 延续凹槽底色、轻微内阴影与小号文字，承载辅助状态。
- **原生录入与编辑：** `config_flow.py` 使用 HA Config/Options Flow 的数字框（`NumberSelectorMode.BOX`）、日期和状态选择；Lovelace 编辑器使用 `ha-form`。这些控件由 HA 主题负责，没有集成级全局表单样式。详情卡内部付款输入框的样式不能套给原生流程。

## Do's and Don'ts

### Do:

- Do 沿用分类色、HA 主题变量及每个组件的原有后备值。
- Do 保留原详情、汇总与独立小卡各自的圆角、阴影和信息层级。
- Do 将窄容器和弹窗媒体规则限定在对应组件。

### Don't:

- Don't 缩小或替换原详情卡来充当独立小卡。
- Don't 将模拟页的明暗背景、字体或图标替身升级为集成全局规范。
- Don't 把详情内字段样式变成原生 HA 表单的全局样式。
- Don't 将既有检测发现升级为新增界面的规则；原字体、回弹与两处 width 过渡只记录兼容现状，未整改。
