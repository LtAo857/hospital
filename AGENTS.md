# hospital 项目协作约定

除非用户另有指示，每完成一项独立改动并通过相关测试后，立即提交并推送到 GitHub 和 Gitee。这个约定适用于当前项目，不需要逐次确认。

1. 开始前检查当前分支、工作区和两端同名分支。保留用户已有改动，只暂存本项涉及的文件或代码块。
2. 按改动范围运行测试并检查结果。跨模块改动要覆盖涉及的模块。测试失败或缺少必要验证时，先排查修复，仍受阻时说明原因，暂缓提交和推送。
3. 用 `git diff --cached --check` 检查暂存内容，确认没有凭据、私钥、患者隐私或本地配置。使用仓库配置的 LtAo 身份，每项改动单独提交。
4. 用 `git remote get-url --push --all origin` 核对推送目标。本机 `origin` 的两个 SSH 推送地址分别指向 GitHub 和 Gitee 的 `LtAo857/hospital`，执行一次 `git push` 即可双推。新克隆不会继承本机配置，需要先核对并补齐推送地址。
5. 用 `git ls-remote` 分别核对两端同名分支与本地 HEAD 的提交 ID。双推分两次传输，单端失败时排查并重试，若历史分叉则保留双方提交，避免强推。汇报测试、提交 ID 和两端结果。

## 常用验证

- Python NLU 离线测试用 `(cd nlu-service && python3 -m unittest discover -s tests -v)`。
- Java 模块用 `mvn -f patient-wx-api-mysql/pom.xml test` 或 `mvn -f hospital-api-mysql/pom.xml test`。
- 管理前端在 `hospital-vue` 目录运行 `npm run build`，界面改动还要检查实际页面。
- 小程序在微信开发者工具中验证受影响的交互。文档和配置改动按内容检查链接、命令或配置行为。
