---
name: review-sap-skill
description: 外部 SAP 审阅 skill：五维度审核与模块化报告、版本化检查表、逐条 JSON 暂存生成 Excel 问题清单、docx 批注需确认
type: project
---

`review-sap` 是显式调用的外部 SAP 审阅 Skill，不改写 SAP、不出具批准或合规结论，与 `generate-sap`（撰写）分工。

**当前范围** v1.2.0 按 STR、INT、PRO、PRG、MTH 五个维度核查，方法错配按本研究证据及统计后果分级。所有实际 TTE 分析均触发删失专项检查。

**检查表** `assets/review-checklist.yaml` v1.0.0 将变更披露与一致性分别判定。检查表以 Gamble 2017 为 STR 主干，辅以 Homer 2022 早期研究扩展（主题级映射）、ICH E9/E9(R1)、SPIRIT 2025、ICH M11 和 CDISC ADaM 原则。NMPA 2016、ADaM、FDA TCG 仍待核验，待核验来源不可单独支撑 Critical 或 Major。

**输出** Excel 和对话摘要按统计模块组织意见。先列本研究问题、影响与修改意见，再附直接依据及适用的同类研究支持。审阅意见与证据按编号关联。原文、覆盖和参数对照各自列页，Word 批注按需生成副本。

**可靠性约束** 逐条校验 JSON 后暂存。`check` 校验适用检查项的唯一覆盖结论、对照证据和问题与覆盖的双向关联。无专用设计标签时用空列表。Excel 将输入证据保留为文本，Word 将无法唯一定位的批注报告为未锚定。
