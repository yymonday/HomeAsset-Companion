# 设计记录与证据范围

截图、检测明细与内部评审报告仅保存在开发机 `.impeccable/review/`，不随 GitHub 源码提交；下文路径是本地证据定位，不代表仓库附件。

本次仅补建根目录 `DESIGN.md` 与 schemaVersion 2 sidecar，记录既有系统及批准的小卡扩展。原来没有 `DESIGN.md` 不构成重设计授权；品牌描述直接采用用户确认的“柔和底色、分类色、圆角、轻阴影，沿用原设计”。不合成源码未定义的色阶，不新增全局主题、字体或断点。

| 已核对的本地源码 | 记录内容 |
| --- | --- |
| `custom_components/device_companion/frontend/device-companion-card.js:67–186`、`:525–542` | HA 变量及后备值、原字体与数字层级、24px 外壳、独立阴影、局部付款样式、分类色。 |
| `custom_components/device_companion/frontend/device-companion-summary.js:34–94`、`:223–230` | 汇总自身文字后备和阴影、24px 外壳、统计色、继承字体、四/二/一列的组件规则。 |
| `custom_components/device_companion/frontend/device-companion-compact-card.js:16`、`:63–132`、`:159–179`、`:208–214` | 相同分类色、20px 小卡、HA 字体变量、220px 容器窄排、480px 弹窗适配、复用详情与关闭焦点回归。 |
| `custom_components/device_companion/config_flow.py:100–122` 及原生 selector 调用 | 数字框、折叠设置、日期与选择控件；样式归 HA，不存在本集成的全局表单样式。 |

sidecar 仅补充前置信息无法承载的阴影、局部动效及叙述，不建立组件目录。主题仍由 HA 提供；生产图标仍使用 `ha-icon`，不新增 SVG、位图或原生表单仿制皮肤。局部响应规则直接记录于 `DESIGN.md`，不写成全局 `breakpoints`。

依据已完成的本地报告 `.impeccable/review/finish-review.md`：`disposition: ship`，`material_fixes: none`；仅覆盖本地合成预览、七张截图与源码抽样。截图位于 `.impeccable/review/`：`desktop.png`、`user-810.png`、`desktop-dark.png`、`mobile.png`、`mobile-dark.png`、`mobile-modal.png`、`mobile-modal-dark.png`，均为本地证据，不是产品资产；本扩展没有 shipping rasters。

未规范化、未修复的既有检测发现见本地 `.impeccable/review/detector.json`：详情卡字体（68 行）、旧回弹（77 行）、两处 width 过渡（118、157 行）。保留原字体记录只服务于旧卡兼容；不把这些发现变成新增界面的设计要求。汇总条也保留源码原有 width 过渡，不将其补成推荐动效。

文档与已抽样源码未见新增冲突。剩余核验边界沿用评审：未独立复跑产品测试，未作真实 HA 安装、原生流程视觉、生产 MDI 几何或手机/WebView 验收；主任务提供的测试和操作结果仍属于其证据，不转记为本次独立通过。
