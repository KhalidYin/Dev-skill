"""Display labels for Chinese review workbooks. Bundle with each standalone skill."""
import re

SEVERITY = {"Critical": "严重", "Major": "主要", "Minor": "次要", "Editorial": "编辑性", "Query": "待确认"}
STATUS = {"Open": "待处理", "Responded": "已回复", "Closed": "已关闭"}
COVERAGE = {"pass": "通过", "finding": "发现问题", "not-applicable": "不适用",
            "not-assessable": "无法评估", "sap-detail": "由统计分析计划细化"}
SCOPE = {"full": "全文", "excerpt": "节选", "unavailable": "未提供"}
ROLES = {"protocol": "研究方案", "protocol-amendment": "方案修订", "sap": "统计分析计划",
         "crf": "病例报告表", "charter": "章程", "simulation": "模拟报告", "sop": "标准操作规程",
         "other": "其他资料", "collection-spec": "数据采集规范", "external-spec": "外部数据规范",
         "iwrs": "交互式网络随机化系统", "coding-spec": "编码规范", "template": "模板",
         "agency": "监管机构文件", "dmp": "数据管理计划", "adam-spec": "分析数据集规范",
         "dmc_charter": "数据监查委员会章程", "sponsor_sop": "申办方标准操作规程",
         "shell": "统计输出样表", "convention": "通用约定", "reference": "参考资料"}


def numbers(keys, label):
    """Keep unambiguous numeric suffixes, including when records arrive out of order."""
    keys = sorted(keys)
    result = {}
    used = set()
    for key in keys:
        match = re.search(r"([0-9]+)$", key)
        if match:
            number = int(match[1])
            if number not in used:
                result[key] = f"{label}{number:03d}"
                used.add(number)
    next_number = 1
    for key in keys:
        if key not in result:
            while next_number in used:
                next_number += 1
            result[key] = f"{label}{next_number:03d}"
            used.add(next_number)
    return result
