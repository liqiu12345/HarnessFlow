# 审查题来源

`owasp_python/` 是 OWASP Benchmark for Python 在 commit `f1291485808b66e20ddb6b01b10dc71b3df8c8ba` 的代码注入、命令注入和 SQL 注入三类源码，许可为 GPL-3.0，见同目录 `LICENSE`。答案不在这些源码里，而在 `eval/labels/`。

其余公开类别没有复制，数量记在 `owasp_python.lock.json`，本次不扫描、不计分。

`custom/` 是五条现有规则的自建对照，文件名不表示标签。开发冒烟用的两道题也在这里，不进入 test 分母。
