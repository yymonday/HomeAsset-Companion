---
version: 1
slug: "mpanion-frontend-device-companion-card-js-4a449fe8"
primary_target: "custom_components/device_companion/frontend/device-companion-card.js"
related_targets: []
---

# 日均详情：闲置节点实施契约

已确认范围：主体设备转闲置时记录日期和当时日均，持有期间继续沿原算法计算；恢复使用追加节点。只做本地实现和模拟验证，不安装真实 HA、不推送。分类目录、主力/备用角色、第二套日均及费用口径变更不在范围内。

模式：Operate，沿用既有视觉体系的局部扩展。

## Direction contract

THESIS: 当前日均与当时数值分清，不把闲置误读成停止摊薄，也不把历史金额按今天价格重算。

OWN-WORLD: 沿用原分类色、HA 明暗主题、柔和表面、14px 圆角与轻阴影；文字和 MDI 体系保持原样。节点采用平直列表，不新增指标卡或常驻时间线。

STORY: 用户仍在原生命周期表单选择闲置或正常使用；在原详情卡展开「日均详情」，看到状态日期与固定的当时日均。未知历史明确缺失，不假装为零。

FIRST VIEWPORT: 原名称、陪伴天数、历史日均和费用标签保持顺序及尺寸；费用标签后新增默认折叠的「日均详情」。展开后先解释持续计算，再按发生顺序显示节点。小卡片不增加行，点击进入原详情，关闭回到概览。

FORM: 既有组件的局部扩展，code-led，seed key incumbent-idle-daily-observation；普通延伸，无概念抽签和新视觉世界。标志交互为原生 details 展开，实体刷新不关闭，原生键盘与焦点可用；不新增动画。

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## 数据与兼容

- 新增可选 `options.lifecycle_cost_history`，不改已有字段、实体/子项目 ID、版本或费用公式。无该字段的配置仍直接工作；读、setup、reload 和迁移不补写历史。
- 主体资产显式跨越闲置边界时在条目锁内追加，状态与节点同一次更新。相同状态再次提交不追加。
- 每条包含稳定 `id`、`changed_at`、`from_status`、`to_status`、`historical_daily_cost`。当时金额复用实体的分项计算；零和既有负净投入均如实保留。
- 旧闲置仅保留确知的状态日期，不重算过去金额。金额 `null` 为未记录，缺失日期明确标注；恢复时保留已知旧闲置节点。
- 当前日均继续计算；后续费用、日期或状态编辑不回写过去节点。配件、耗材、纪念、订阅不新增节点。
- 没有新的业务服务或真实数据操作；原生命周期服务、旧快捷服务和 Options Flow 共用同一写入逻辑。
