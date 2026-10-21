# 日均详情：设计证据

2026-10-21。仅记录本地「主体资产闲置日均节点」的既有体系延伸（Operate）；本轮只新增此文档。

截图和内部评审报告仅保存在开发机 `.impeccable/review/`，不随 GitHub 源码提交；下文路径是本地证据定位，不代表仓库附件。

## 范围与结论

已读取 `PRODUCT.md`、`DESIGN.md`、`.impeccable/design.json`、[实施契约](DAILY_COST_NODES.md)及对应 [surface brief](../.impeccable/surfaces/mpanion-frontend-device-companion-card-js-4a449fe8.md)，按 shipped `impeccable_documenter` 与 `reference/document.md` 核对已完成实现。沿用既有视觉体系，不重写规范，不将本次列表样式升级为系统规则；无新视觉世界、comp 或新增产品栅格资源。

本地收尾报告 `.impeccable/review/daily/finish-review.md` 的 `persistence`、`fidelity`、`ceiling`、`material_fixes`、`keep` 五节完整，结论为 `disposition: ship`，仅限 LOCAL ONLY 的实现与模拟证据。本轮查看源码、既有基线与六份截图，不另作完整后端审计。

## 与既有卡片的对照

依据[原详情卡源码](../custom_components/device_companion/frontend/device-companion-card.js)及其工作区 diff，对照 HEAD 的既有样式：

- 配色与材质：分类色、HA 明暗表面、主次文字和轻阴影保留；节点使用原文字变量与细分隔线，没有新增底色、指标套卡或常驻时间线。
- 字号：标题 1.3rem、陪伴天数 3.8rem、原统计值 1.15rem 保留。新增列表使用 0.75／0.78／0.8／0.9rem，金额为等宽数字；这些只是该局部的实现证据，不新增全局字阶或 0.8rem 列表规范。
- 尺寸与层级：原完整卡的 24px 外圆角、24px 内距、14px 统计面板圆角及主内容尺寸保留；名称、陪伴天数、历史日均、费用标签顺序不变。「日均详情」位于费用标签后，默认折叠，展开自然增加内容高度。独立小卡不增加节点行，仍打开原详情。
- 交互：原生 `details/summary`、44px 最小触达高度、可见焦点圈、语义日期与窄屏换行。刷新只按需替换节点行，保留 details 元素及展开状态；没有新增动画。关闭详情后返回小卡、焦点和滚动恢复的动态结果引用验证记录。

`lifecycle.py` 复用既有实体计算，仅在主体显式跨越闲置边界时向可选 `options.lifecycle_cost_history` 追加固定观测。当前日均继续沿原口径计算，旧节点不随后续费用或天数回算；旧记录只保留确知日期，未知金额明确「当时日均未记录」，不猜测、不冒充零。已有字段和稳定 ID 不因本次延伸重建。

## 六份捕获

本轮逐张查看并用 Pillow 完整解码，内容与评审场景相符；均来自[明确标注的本地 fixture](../tests/fixtures/daily-cost-preview.html)。

| 文件（位于 `.impeccable/review/daily/`） | 实际像素 | 可见证据 |
| --- | --- | --- |
| `desktop.png` | 1265 × 865 | 明色原卡与独立小卡；当前 ￥92.31，闲置 ￥120.00，恢复 ￥92.31 |
| `user-1280.png` | 1265 × 865 | 同一 1280px 用户视口，与 desktop 字节相同 |
| `mobile.png` | 375 × 1237 | 390px 明色，两卡上下排列，节点展开可读 |
| `mobile-dark-modal.png` | 390 × 844 | 深色原详情弹窗、关闭入口及两个节点 |
| `mobile-dark-legacy.png` | 375 × 1168 | 深色旧闲置日期 2026-10-01，明确金额未记录 |
| `desktop-dark-empty.png` | 1265 × 749 | 深色空状态，说明何时产生闲置节点 |

六份均为 IAB 返回的 JPEG 字节，沿既有命名保存为 `.png`，完整解码有效；不改名、不转码。1265／375px 为含滚动条视口对应的 full-page 内容宽度。desktop 与 user-1280 的 SHA-256 同为 `21aa53485485025cb774ec93723a68a1c861646350c0ce1ce6b08d996674cd41`，不计作两次独立验证。fixture 的主题值、双卡排布与图标几何是模拟装置，不进入系统规范或真实 HA 图标验收。

## 验证与未规范化项

[最新验证记录](TEST_DAILY_COST_NODES.md)为 193 Python＋47 Node 通过；评审引用的较早记录为 192＋47。随后增加的边界修复仅涉及后端：等待条目写锁跨越午夜后，在锁内读取实际保存日；未改变产品 UI，所附截图仍适用。本轮未复跑测试或动态交互，截图只证明渲染状态，交互、并发及重启恢复结果按验证文档引用。

静态检测此前仅运行一次，输出被截断；既有字体、回弹曲线、width 过渡及未完整文档化色值／字号提示作为既有差异保留，未整改、未规范化。本次邻近字号也有 advisory，未借此创设新规则；不声称告警清零，不重跑检测。

真实 HA 安装、手机 WebView、用户业务及所有主题的完整无障碍验收均未执行。本轮没有启动浏览器或服务器，没有产品代码、其他文档、业务数据写入，也没有提交、推送或发布。

## 规范文件保全

以下为本轮写入前后核对的 SHA-256；均与指定基线一致，两份文件逐字节保留。

| 文件 | SHA-256 |
| --- | --- |
| `DESIGN.md` | `5beb915ab4ffc371e922043c8ba057f5d739428f0e47c8b2ad190faa01349b9f` |
| `.impeccable/design.json` | `91d7edf3c92c443e7dca5d4b72d9127cac861beb343408130655c11e4c76f3f7` |
