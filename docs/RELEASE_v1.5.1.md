# HomeAsset Companion 1.5.1

## 家庭资产与日常维护

- 记录设置按实际类型显示。可以直接选择已有耗材或配件，返回列表切换项目，分别设置订阅日历和到期提醒。
- 详情卡支持登记维修、查看保修与设置耗材低余量提醒。已有记录默认不开启低余量通知。
- 原版和窄版汇总卡支持资产待办、名称搜索、分类与状态筛选。可按净投入或陪伴天数排序，筛选不改变汇总金额。
- 账单调整支持在符合条件时撤销最近一笔。旧订阅的闲置状态会提示核对，系统保留原值。
- 管理员可下载本地备份并进行只读预检。卡片未开放恢复写入。备份包含全部记录与相关图片，请妥善保管。

## 升级

1. 先创建完整的 Home Assistant 备份，保留配置和图片。通过 HACS 安装需要 Home Assistant 2026.6.0 或更新版本。
2. 在 [HACS 自定义仓库](https://my.home-assistant.io/redirect/hacs_repository/?owner=yymonday&repository=HomeAsset-Companion&category=integration) 中安装或更新集成，或使用本版本源码中的 `custom_components/device_companion`。检查配置后重启 Home Assistant。
3. 在「设置 → 仪表盘 → 资源」中修改已有资源的版本参数，按实际需要注册卡片。类型为 JavaScript 模块。两种汇总布局共用一条资源。

```text
/device_companion/device-companion-card.js?v=1.5.1
/device_companion/device-companion-summary.js?v=1.5.1
/device_companion/device-companion-compact-card.js?v=1.5.1
```

刷新浏览器或手机 App。原有卡片类型、Config Entry V2、实体编号和公开服务继续保留。先核对一条记录及其配件和耗材。若要回退，请先保存最新数据并检查旧版对新增字段的支持情况，避免用旧备份覆盖新记录。

[使用说明](https://github.com/yymonday/HomeAsset-Companion#readme) · [反馈问题](https://github.com/yymonday/HomeAsset-Companion/issues)
