# 错误诊断实施与验收
- [ ] 在 tests/test_error_guidance.py 复现磁盘、输入、网络误判；error_catalog.py 统一阶段、影响、操作和可复制字段。运行 python -m pytest tests/test_error_guidance.py。
- [ ] tasks/models.py 按任务状态和附件结果派生展示结果；app.py 输出探测指引；task-center.js、use-form.js 和转换页展示步骤，验证旧记录和脱敏。
- [ ] 复用健康检查及附件任务，检查归属和重复执行。使用临时目录、真实输入和本地 HTTP 验证失败、恢复、主文件哈希及环境检查。
- [ ] 运行回归并记录仍未覆盖的场景。
