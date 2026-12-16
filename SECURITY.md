# 安全

本工具会保存客户的财务资料。部署时请注意：

- 对外提供上传链接时一定要用 HTTPS（见 [docs/部署.md](docs/部署.md)）。
- 数据目录里的 `secret.key` 和 `daizhang.db` 不要外传；备份文件同样要妥善保管。
- 上传链接默认 30 天过期，不用了可以在客户详情里作废。
- 员工离职时在"设置 → 账号"里停用其账号。

## 报告漏洞

发现安全问题请不要公开提 issue。请使用 GitHub 仓库的 "Security → Report a vulnerability" 私下报告。
