[English](README.md) · [한국어](README.ko.md) · **中文** · [日本語](README.ja.md)

# ⚡ Pickle 例程点数节省诊断工具

[![GitHub stars](https://img.shields.io/github/stars/lsszz2100/pickle-credit-optimizer?style=social)](https://github.com/lsszz2100/pickle-credit-optimizer/stargazers)

这款韩语界面的小应用根据本地例程的名称、运行周期和记录，估算优化前后的点数消耗。

- 查看过去 30 天内通过免费预检查跳过 AI 调用的次数。
- 查看 24 小时内的任务分布，找出运行集中的时段。
- 在实时和手动模式下查看例程健康评分（满分 100 分）、等级（S 至 D）以及五项指标中最薄弱一项的改进建议。
- 用相对单位模拟每日消耗，估算点数可用时间的变化。
- 比较维持现状、优化推荐例程、优先优化高消耗例程和全部优化四种方案。
- 将本地扫描结果保存为 Markdown 摘要、CSV 例程表或 JSON 数据。
- 无法读取本地例程时，可手动输入并模拟。
- 按照[三步安装指南](README.md#-install-in-three-lines)在 Pickle 中安装。
- 第一次使用 Pickle？可通过[此邀请链接](https://pickle.com/i/DTPK7SW3)（邀请码 `DTPK7SW3`）安装；完成邀请后，双方各获得一张单日用量重置券（可在韩国、美国、日本、香港、新加坡和土耳其使用）。
- [源代码仓库](https://github.com/lsszz2100/pickle-credit-optimizer)采用 [MIT 许可证](LICENSE)。

## 测试

运行 `python3 -m unittest discover -s tests` 可检查评分等级边界、异常输入和 Markdown、JSON 报告。安装 Node.js 后还会对比 Python 与手动模式的评分结果。
