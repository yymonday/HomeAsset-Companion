---
version: 1
slug: "anion-frontend-device-companion-images-js-d1682d6e"
primary_target: "custom_components/device_companion/frontend/device-companion-images.js"
related_targets: ["custom_components/device_companion/frontend/device-companion-card.js","custom_components/device_companion/frontend/device-companion-compact-card.js"]
---

# 图片管理：已授权的本地修复

范围：落实图片上传审查的 1–5 项，不改资产费用、生命周期或真实 HA 数据。模式 Operate，用户在明暗主题的电脑及手机 HA 页面完成一次有明确目标的图片修改。沿用 DESIGN.md，不创建新视觉体系。

## Direction contract

THESIS: 上传与绑定是同一次明确提交，未写回对象前不称成功。旧卡片覆盖图不会悄悄迁移。

OWN-WORLD: 继承 HA 主题、原分类色、柔和表面、圆角和轻阴影，系统字体。状态靠文字表达，不只靠颜色。

STORY: 选择已存在的物品或子项目，选图预览，确认保存；失败保留预览并可重试。移除回到默认图标。管理员按需核对疑似闲置图片，再确认移到可恢复暂存。

FIRST VIEWPORT: 受保护的原生弹窗，顶部标题与关闭，目标选择紧邻预览；文件限制就在选择按钮下方；确认保存与取消草稿在同组。窄屏纵向排布，底部提示不覆盖操作。

FORM: 既有详情弹窗的局部扩展，code-led，seed key incumbent-image-reliability；无概念抽签，不改大卡片体积。唯一新交互是固定目标后的预览—明确保存—真实完成反馈。

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## 安全与兼容

- 默认图写入 Config Entry `data.device_image`，子项目沿用稳定 ID 和 `options` 内 `image`；旧 `config.image` 覆盖继续有效，在卡片编辑器显式取消覆盖。
- 新接口锁定目标并保存请求回执；相同请求重试只返回原结果，不把后来更换的图片覆盖回去。
- 保持认证、5 MB、PNG/JPEG/WebP、随机文件名。完整解码后校正方向、去元数据，输出不超过 1280px 展示图与 256px 缩略图；不改旧图片文件。
- 清理为管理员手动功能：核对 Config Entries、仪表盘、配置文件，保留最近 24 小时图片及同组展示/缩略图。预览有效 10 分钟，确认时重新核对；扫描不完整禁用移动。
- 无法证明动态模板、外部或未保存卡片引用，必须人工确认。只移入私有 `.storage/device_companion_image_trash/`，可恢复，不自动永久删除。
- 本地模拟和自动测试不是实际 HA/WebView 验收；安装、推送、发布另行授权。
